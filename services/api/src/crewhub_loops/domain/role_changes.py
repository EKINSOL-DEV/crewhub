"""CL-853: a human admin gives an account a project role by hand, or takes one away.

WHO: an enabled human admin in their own browser session. Never a key, a terminal login or an
agent; it is read again inside the write transaction.

FIRST THE PREVIEW: what this account may do in the project with the roles it has and with the
roles it would have, what it loses, and where each role comes from. The change carries the hash of
that preview, worked out again in the write transaction, so what is done is what was shown.

THE LIMITS, all on the server:
* A project without a first version of its roles gives nothing. This is no side road for filling.
* `MAY_HOLD` says per role which kind of account may hold it. The rest is refused.
* What was given by hand (or at the end of a restriction) is taken away here, and so is a role that
  a person has from their account. That one stays away here until somebody gives it again
  (`restriction._kept_away`). What an agent has from its place (a member, the lead) would come back
  at the next change, so it is refused with the place where it ends.
* An admin may give themselves a role; the preview, the revision and the audit row say so. The rule
  of two people for a sensitive class compares persons, not roles (`intake_history`).
* A role of the owner is taken away by the owner only.
* Taking away also works for an account that is off or gone, in an archived project, for a role this
  version does not know, and when the event or the audit row cannot be written: the revision holds
  who, when and what.
* The open requests for the owner's click about the same agent in the same project end with it.
  Taking away never fails on that; giving does.

While the roles are not in force they allow and refuse that account nothing. The answer says so
(`inForce`). One thing counts at once: whether the agents that a person asked something may still do
it, while the write boundary for agents is on (`stood_then`). The preview says it (`agentsAsked`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass, replace
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import still
from crewhub_loops.auth.cli_logins import session_alive
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.auth.permission_roles import EXPLICIT_ONLY_ROLES, INTAKE, LEAD_TRIAGE, ROLES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_access,
    audit,
    held_roles,
    lead_triage,
    plugin_permissions,
    project_access,
    request_ends,
    restriction,
    role_contents,
    stood_then,
)
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project, project_is_archived
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import approval
from crewhub_loops.ids import new_id

log = logging.getLogger(__name__)
MANAGE = approval("project.manage_access")  # for the write journal

Change = Literal["give", "take"]
Holder = Literal["person", "admin", "requester", "agent"]
GIVE_AUDIT, TAKE_AUDIT = "project-access.give", "project-access.take"
BY_HAND = frozenset({"admin", "conversion"})  # the sources a person decided on
_ENDS_HERE = BY_HAND | {"standard"}  # `standard`: what a person has from their account
_AGENTS = frozenset({"agent", "designated_lead", "operator", "router"})
_EXPLICIT = frozenset(role.id for role in EXPLICIT_ONLY_ROLES)
HISTORY_CAP = 50
_RANK = {"deny": 0, "conditional": 1, "allow": 2}

# Which kinds of account may be given a role by hand, written out: a new role is given to nobody
# until it stands here. An admin does the ordinary work already, so for them only the roles that
# nobody has without a gift. The last three follow from what an agent is.
MAY_HOLD: dict[str, tuple[Holder, ...]] = {
    "viewer": ("person", "agent"),
    "contributor": ("person", "agent"),
    "planner": ("person", "agent"),
    "reviewer": ("person", "agent"),
    "project_admin": ("person",),
    "intake": ("person", "admin", "requester"),
    "triager": ("person", "admin"),
    "sensitive_reviewer": ("person", "admin"),
    "lead_agent": (),
    "kept_agent_work": (),
    "lead_triage": (),
}
_NAMES: dict[Holder, str] = {
    "person": "an ordinary person",
    "admin": "an admin",
    "requester": "a restricted requester",
    "agent": "an agent",
}
_FOLLOWS = {
    "auto": "it follows from being the lead of a project with Intake on",
    "legacy": "it follows from what this agent is: a member, the lead, an operator or a delivery"
    " agent. Change that instead",
}
_FROM_RIGHT = "it comes from the project admin right of this agent. Take away that right instead"


def _holder(standing: model.Standing) -> Holder | None:
    """None for an account that never holds a project role: a reader, a builder, a probe."""
    who = standing.principal
    if who.kind == "user":
        if who.restricted:
            return "requester"
        return "admin" if who.role == "admin" else "person"
    return "agent" if _AGENTS & set(caller_kinds(who)) else None


def _counting(
    standing: model.Standing, now: held_roles.Here, live: list[tuple[str, str]], who: str
) -> tuple[model.Grant, ...]:
    """The stored roles that give something now, by the same facts as `held_roles`."""
    known = {role.id for role in ROLES}
    return tuple(
        model.Grant(who, role, source)
        for role, source in live
        if role in known
        and role in now.carried.get(source, ())
        and (role not in _EXPLICIT or source in ("admin", "auto"))
        and (role != LEAD_TRIAGE.id or bool(now.carried["auto"]))
        and (not now.restricted or role == INTAKE.id)
    )


_NEVER = ("deny", "deny")


def _ruled(contents: role_contents.Contents) -> list[str]:
    """What a rule of the project decides: its changes, and what is put straight into a status when
    the move there has a rule."""
    changes = [change for change, _ in contents.rules]
    return [*changes, *(way for way, (_, rule) in model.BESIDE.items() if rule in changes)]


def _compare(
    standing: model.Standing,
    leads: bool,
    owner: bool,
    project_id: str,
    before: tuple[model.Grant, ...],
    after: tuple[model.Grant, ...],
    contents: role_contents.Contents,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Per action of a project what the roles allow before and after, cut to the ceiling of the
    kind of account. And per status change with a rule of its own in this project, because there the
    actions do not say it. An account that is off counts as on, or the loss would not show."""
    who = standing.principal.id
    seen = model.preview(
        "active",
        (
            model.Project(
                project_id,
                False,
                who if leads else None,
                (replace(standing, enabled=True),),
                tuple(project_access.RoleRow(g.principal_id, g.role, g.source, 1) for g in before),
                after,
                contents,
            ),
        ),
        owner_id=who if owner else None,
    )[0].principals[0]
    named = {action.id: action for action in catalogue.actions(scope=catalogue.PROJECT)}
    ruled = model.status_changes(seen)
    changes = [
        {"id": change, "now": ruled[change][0], "after": ruled[change][1]}
        for change in _ruled(contents)
        if ruled.get(change, _NEVER) != _NEVER
    ]
    actions = [
        {
            "id": row.id,
            "name": named[row.id].name,
            "summary": named[row.id].summary,
            "more": named[row.id].more,
            "now": row.current,
            "after": row.proposed,
        }
        for row in seen.actions
        if row.id in named and not row.planned and (row.current, row.proposed) != ("deny", "deny")
    ]
    return actions, changes


@dataclass(frozen=True)
class _Row:
    principal_id: str
    role: str
    source: str
    from_rev: int
    to_rev: int | None


def _stored(reader: Reader, project_id: str) -> list[_Row]:
    """Every role row the project ever had, to show it. It allows nothing."""
    return [
        _Row(r["principal_id"], r["role"], r["source"], r["from_rev"], r["to_rev"])
        for r in reader.query(
            "SELECT principal_id, role, source, from_rev, to_rev FROM project_roles"
            " WHERE project_id = ? ORDER BY principal_id, role, source, from_rev",
            (project_id,),
        )
    ]


def _live(rows: list[_Row], who: str) -> list[tuple[str, str]]:
    return [(r.role, r.source) for r in rows if r.principal_id == who and r.to_rev is None]


def _first_version(reader: Reader, project_id: str) -> bool:
    row = reader.query_one(
        "SELECT plan_kind FROM project_access_revisions WHERE project_id = ? AND revision = 1",
        (project_id,),
    )
    return (
        project_access.is_seeded(reader)
        and row is not None
        and row["plan_kind"] in ("seed", "new_project")
    )


def _not_here(project: Any, first_version: bool) -> ApiError | None:
    """Why nobody can be given a role in this project."""
    if project_is_archived(project):
        return ApiError("project_archived", "This project is archived", {"reason": "archived"})
    if not first_version:
        return project_access.no_first_version(str(project["slug"]))
    return None


def _not_given(
    standing: model.Standing, now: held_roles.Here, live: list[tuple[str, str]], role: str
) -> ApiError | None:
    """Why this account cannot be given the role; None when it can."""

    def refuse(reason: str, text: str) -> ApiError:
        return ApiError("conflict", text, {"reason": reason, "role": role})

    kind = _holder(standing)
    if not MAY_HOLD[role]:
        return refuse("never_by_hand", f"The role {role} is never given by hand")
    if kind is None or kind not in MAY_HOLD[role]:
        allowed = " or ".join(_NAMES[k] for k in MAY_HOLD[role])
        return refuse("wrong_kind", f"Only {allowed} can be given the role {role}")
    if not standing.enabled:
        return refuse("account_off", "This account is switched off. Switch it on first")
    if role not in now.carried["admin"]:
        return refuse(
            "not_a_member",
            "This agent does not work in this project yet. Make it a member first",
        )
    if any(role == have and have in now.carried.get(source, ()) for have, source in live):
        return refuse("has_it", "This account has that role already")
    return None


def _refuse_giving(
    reader: Reader,
    project: Any,
    standing: model.Standing | None,
    now: held_roles.Here | None,
    live: list[tuple[str, str]],
    role: str,
) -> None:
    if refusal := _not_here(project, _first_version(reader, str(project["id"]))):
        raise refusal
    if standing is None or now is None:
        raise ApiError("not_found", "No such person or agent", {"reason": "no_account"})
    if role not in MAY_HOLD:
        raise ApiError(
            "validation_error",
            "Unknown role",
            {"field": "role", "role": role, "reason": "unknown_role"},
        )
    if refusal := _not_given(standing, now, live, role):
        raise refusal


def _not_taken(role: str, sources: set[str], *, owners: bool) -> ApiError | None:
    """Why this role with these sources is not taken away here; None when it is."""
    if not sources:
        return ApiError(
            "conflict", "This account does not have that role here", {"reason": "does_not_have_it"}
        )
    if not sources & _ENDS_HERE:
        why = _FOLLOWS.get(min(sources), "nobody gave it by hand")
        if role == "project_admin" and "legacy" in sources:
            why = _FROM_RIGHT  # the one role that an agent has from a right, not from its place
        return ApiError(
            "conflict",
            f"This role is not taken away here: {why}",
            {"reason": "follows_from_account"},
        )
    if owners:
        return ApiError(
            "owner_only", "Only the owner can take away a role of the owner", {"reason": "owner"}
        )
    return None


def overview(
    reader: Reader, slug: str, *, actor: Principal, owner_user_id: str | None
) -> dict[str, Any]:
    """For the page: every account with its roles here, where each comes from and what can be done
    with it, whether the roles are in force, and the newest changes. It allows nothing."""
    plugin_permissions.require_session(reader, actor)
    agent_access.require_human_admin(reader, actor.id)
    project = get_project(reader, slug)
    project_id = str(project["id"])
    first, state = _first_version(reader, project_id), project_access.stored_state(reader)
    closed = _not_here(project, first)
    rows = _stored(reader, project_id)
    accounts = []
    for who in reader.query(
        "SELECT id, display_name FROM principals WHERE kind IN ('user', 'agent')"
        " ORDER BY kind DESC, lower(display_name), id"
    ):
        name = str(who["id"])
        live = _live(rows, name)
        found = held_roles._standing(reader, name, project_id)
        now = held_roles.here(reader, name, project_id)
        kind = None if found is None else _holder(found[0])
        if (found is None or now is None or kind is None) and not live:
            continue  # it never holds a role: a reader, a removed account
        refusals = {
            role: _not_given(found[0], now, live, role)
            for role in MAY_HOLD
            if found is not None and now is not None
        }
        missing = (
            now.mapped - {role for role, source in live if role in now.carried[source]}
            if first and kind == "person" and now is not None
            else frozenset[str]()
        )
        away = restriction._kept_away(reader, name, project_id) if missing else None
        accounts.append(
            {
                "id": name,
                "displayName": str(who["display_name"]),
                "kind": kind,
                "restricted": now is not None and now.restricted,
                "disabled": found is None or not found[0].enabled,
                "yourself": name == actor.id,
                "owner": name == owner_user_id,
                "roles": _roles(live, now, owners=name == owner_user_id != actor.id),
                "keptAway": [r for r in sorted(missing) if away is not None and away(r)],
                "mayBeGiven": [r for r, refused in refusals.items() if refused is None]
                if closed is None
                else [],
                "notGiven": [
                    {
                        "role": r,
                        "reason": (refused.detail or {})["reason"],
                        "text": refused.message,
                    }
                    for r, refused in refusals.items()
                    if refused is not None
                ],
            }
        )
    return {
        "projectId": project_id,
        "slug": slug,
        "state": state,
        "inForce": project_access.in_force(reader),
        "firstVersion": first,
        "closed": None if closed is None else closed.message,
        "leadTriageMissing": lead_triage.missing(reader, project_id),
        "roles": [
            {"id": role.id, "summary": role.summary, "mayHold": list(MAY_HOLD[role.id])}
            for role in ROLES
        ],
        "accounts": accounts,
        "history": _history(reader, project_id, rows),
    }


def _roles(
    live: list[tuple[str, str]], now: held_roles.Here | None, *, owners: bool
) -> list[dict[str, Any]]:
    """One line per stored role and source."""
    lines = []
    for role, source in live:
        refused = _not_taken(role, {source}, owners=owners)
        lines.append(
            {
                "role": role,
                "source": source,
                "byHand": source in BY_HAND,  # a person decided it, or it follows from the account
                "counts": now is not None and role in now.carried.get(source, ()),
                "canBeTaken": refused is None,
                "whyNot": None if refused is None else refused.message,
            }
        )
    return lines


def _history(reader: Reader, project_id: str, rows: list[_Row]) -> list[dict[str, Any]]:
    """The newest revisions first, with whose role began or ended in each. Not the first filling:
    it holds a line for everybody."""
    revisions = [
        r for r in reversed(project_access.revisions(reader, project_id)) if r.revision > 1
    ][:HISTORY_CAP]
    if not revisions:
        return []
    contents = role_contents.history(reader, project_id)
    changes: dict[int, list[dict[str, str]]] = {}
    oldest = revisions[-1].revision
    names = {
        str(row["id"]): str(row["display_name"])
        for row in reader.query("SELECT id, display_name FROM principals")
    }
    for row in rows:
        for number, change in ((row.to_rev, "ended"), (row.from_rev, "began")):
            if number is not None and number >= oldest:
                changes.setdefault(number, []).append(
                    {
                        "principalId": row.principal_id,
                        "displayName": names.get(row.principal_id, row.principal_id),
                        "role": row.role,
                        "source": row.source,
                        "change": change,
                    }
                )
    return [
        {
            "revision": r.revision,
            "kind": r.plan_kind,
            "savedBy": r.saved_by,
            "savedByName": names.get(r.saved_by, r.saved_by),
            "savedAt": r.saved_at,
            "note": r.note,
            "changes": changes.get(r.revision, []),
            "contents": contents.get(r.revision, []),
        }
        for r in revisions
    ]


def preview(
    reader: Reader,
    slug: str,
    principal_id: str,
    *,
    actor: Principal,
    owner_user_id: str | None,
    change: Change,
    role: str,
) -> dict[str, Any]:
    """What the change would do, nothing written, and the hash that its confirmation carries."""
    plugin_permissions.require_session(reader, actor)
    agent_access.require_human_admin(reader, actor.id)
    project = get_project(reader, slug)
    project_id = str(project["id"])
    found = held_roles._standing(reader, principal_id, project_id)
    standing, leads = found if found is not None else (None, False)
    now = held_roles.here(reader, principal_id, project_id)
    rows = _stored(reader, project_id)
    live = _live(rows, principal_id)
    if change == "give":
        _refuse_giving(reader, project, standing, now, live, role)
    else:
        sources = {source for have, source in live if have == role}
        if refusal := _not_taken(role, sources, owners=principal_id == owner_user_id != actor.id):
            raise refusal
    ending = [(have, source) for have, source in live if have == role and source in _ENDS_HERE]
    actions: list[dict[str, Any]] | None = None
    transitions: list[dict[str, str]] = []
    after: tuple[model.Grant, ...] = ()
    if standing is not None and now is not None:
        before = _counting(standing, now, live, principal_id)
        after = (
            (*before, model.Grant(principal_id, role, "admin"))
            if change == "give"
            else tuple(g for g in before if (g.role, g.source) not in ending)
        )
        try:
            actions, transitions = _compare(
                standing,
                leads,
                principal_id == owner_user_id,
                project_id,
                before,
                after,
                role_contents.read(reader, project_id),
            )
        except (ValueError, sqlite3.Error):  # taking away goes on without the list
            if change == "give":
                raise ApiError(
                    "conflict",
                    "What this role would change is unavailable",
                    {"reason": "unavailable"},
                ) from None
            log.exception("What %s loses in project %s is unavailable", principal_id, project_id)
    both: list[dict[str, Any]] = [*(actions or ()), *transitions]
    name = reader.query_one("SELECT display_name FROM principals WHERE id = ?", (principal_id,))
    state = project_access.stored_state(reader)
    body: dict[str, Any] = {
        "change": change,
        "role": role,
        "projectId": project_id,
        "slug": slug,
        "principalId": principal_id,
        "displayName": principal_id if name is None else str(name["display_name"]),
        "yourself": principal_id == actor.id,
        "disabled": standing is None or not standing.enabled,
        "state": state,
        "inForce": project_access.in_force(reader),
        "roles": _roles(live, now, owners=principal_id == owner_user_id != actor.id),
        # taken away here, the account still has the role, because it also follows from what it is
        "stays": change == "take" and any(g.role == role for g in after),
        "agentsAsked": _agents_asked(reader, principal_id, project_id, role, held=change == "give"),
        "actions": actions,
        "transitions": transitions,  # only those with a rule of their own here
        "loses": [a["id"] for a in both if _RANK[a["after"]] < _RANK[a["now"]]],
        "gains": [a["id"] for a in both if _RANK[a["after"]] > _RANK[a["now"]]],
    }
    last = max(
        (max(r.from_rev, r.to_rev or 0) for r in rows if r.principal_id == principal_id), default=0
    )
    return {
        **body,
        "hash": _hash(reader, body, last, _facts(standing, leads), _contents(reader, project_id)),
    }


def _agents_asked(
    reader: Reader, principal_id: str, project_id: str, role: str, *, held: bool
) -> str | None:
    """A fault never stops taking a role away."""
    try:
        return stood_then.after_change(reader, principal_id, project_id, role, held=held)
    except (ValueError, sqlite3.Error):
        if held:
            raise
        log.exception("What %s asked agents in project %s is unreadable", principal_id, project_id)
        return None


def _facts(standing: model.Standing | None, leads: bool) -> list[object] | None:
    """What the account is. It is part of the hash by itself, so a change in it counts too when the
    list of actions happens to look the same."""
    if standing is None:
        return None
    return [
        sorted(caller_kinds(standing.principal, designated_lead=leads)),
        standing.enabled,
        standing.member,
        standing.admin_right,
        standing.external,
        standing.installation_lead,
        standing.principal.restricted,
    ]


def _contents(reader: Reader, project_id: str) -> list[object] | None:
    """What the roles contain here and the status rules, as stored; None when it cannot be read,
    which never stops taking a role away."""
    try:
        found = role_contents.stored(reader, project_id)
    except sqlite3.Error:
        return None
    return [sorted(found.own), sorted(found.actions), sorted(found.rules)]


def _hash(
    reader: Reader,
    body: dict[str, Any],
    last: int,
    account: list[object] | None,
    contents: list[object] | None,
) -> str:
    """What was shown, what the account is, what the roles contain here, and the newest change of
    its roles here and of its restriction: a confirmation from before a whole give and take never
    applies after it."""
    hashed = {
        **body,
        "account": account,
        "contents": contents,
        "lastRevision": last,
        "restrictionSeq": project_access.restriction_seq(reader, body["principalId"]),
    }
    return hashlib.sha256(
        json.dumps(hashed, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def apply(
    db: Database,
    bus: Bus | None,
    slug: str,
    principal_id: str,
    *,
    actor: Principal,
    session: str,
    owner_user_id: str | None,
    change: Change,
    role: str,
    expected_hash: str,
) -> dict[str, Any]:
    """The change, in one transaction. A role is given only when the preview is still what it was;
    one that is still there is taken away whatever else changed. `session` is the
    stored hash of the admin's browser session: it must still be alive in the transaction, just
    as their own right (`preview` asks that one again)."""
    operation_id = new_id("op_")
    giving = change == "give"
    if not giving:
        still.only_takes_away()
    with write_tx(db, bus) as tx:
        # not left to the event: taking a role away goes on without it
        tx.assert_not_frozen(actor.id)
        if session_alive(tx.conn, session, actor.id) is None:
            raise ApiError(
                "unauthenticated", "Your session has ended: sign in again", {"reason": "session"}
            )
        shown = preview(
            tx,
            slug,
            principal_id,
            actor=actor,
            owner_user_id=owner_user_id,
            change=change,
            role=role,
        )
        if giving and shown["hash"] != expected_hash:
            raise ApiError(
                "stale",
                "Something changed since the preview: look at it again",
                {"reason": "stale"},
            )
        project_id = shown["projectId"]
        ending = () if giving else [(role, r["source"]) for r in _ends_here(shown, role)]
        revision = restriction._revise(
            tx,
            project_id,
            principal_id,
            operation_id,
            "save",
            actor.id,
            ending,
            (role,) if giving else (),
            given_as="admin",
            note=f"{'Gave' if giving else 'Took'} the role {role} "
            + (f"{'to' if giving else 'from'} {principal_id}")
            + (" (themselves)" if shown["yourself"] else ""),
            must_tell=giving,
            action=MANAGE,
        )
        # "No fault" is not "done": look at what is really stored
        left = _live(_stored(tx, project_id), principal_id)
        if ((role, "admin") in left) is not giving or (not giving and set(ending) & set(left)):
            raise ApiError("conflict", "The role was not changed", {"reason": "not_changed"})
        request_ends.role_changed(tx, principal_id, project_id, given=giving)
        _audit(tx, shown, actor.id, operation_id, revision)
    return {
        "principalId": principal_id,
        "role": role,
        "change": change,
        "operationId": operation_id,
        "revision": revision,
        "inForce": shown["inForce"],
    }


def _ends_here(shown: dict[str, Any], role: str) -> list[dict[str, Any]]:
    return [r for r in shown["roles"] if r["role"] == role and r["source"] in _ENDS_HERE]


def _audit(tx: Tx, shown: dict[str, Any], actor_id: str, operation_id: str, revision: int) -> None:
    giving = shown["change"] == "give"
    try:
        with tx.savepoint():
            audit.record(
                tx,
                actor_id=actor_id,
                action=GIVE_AUDIT if giving else TAKE_AUDIT,
                target_id=shown["principalId"],
                outcome="given" if giving else "taken",
                evidence={
                    "projectSlug": shown["slug"],
                    "role": shown["role"],
                    "revision": revision,
                    "operation": operation_id,
                    "yourself": shown["yourself"],
                    "state": shown["state"],
                },
            )
    except Exception:
        if giving or not tx.conn.in_transaction:
            raise
        log.exception("Revision %s of project %s has no audit row", revision, shown["projectId"])
