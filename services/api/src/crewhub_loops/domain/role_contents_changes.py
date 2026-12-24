"""CL-853: a human admin decides what the roles contain in one project, and its status rules.

WHO: an enabled human admin in their own browser session, read again in the write transaction. It
hangs on being an admin of the installation, never on a role in the project, so no contents can
shut out the person who must be able to change them back.

FIRST THE PREVIEW: per account what it gains and loses, per action and per status change, and what
nobody can do any more. That last part needs a yes of its own. The change carries the hash of the
preview. The calculation runs outside the write transaction; inside it the facts are read again and
must be the very same.

A SAVE gives one or more roles new contents (or the standard, `None`), and may give the whole list
of status rules (`{}` is the standard). Every role in it ends ALL its live actions in the same
revision, also what an earlier fault left behind, and only then gets the new ones.

BACK TO THE STANDARD always works: in an archived project, for a stored name this version does not
know, and when the comparison cannot be made (`accounts` is then null).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check as check
from crewhub_loops.auth.cli_logins import session_alive
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_roles import ROLES, roles_for
from crewhub_loops.auth.permission_transitions import MOVES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_access,
    audit,
    plugin_permissions,
    project_access,
    project_access_standing,
    restriction,
    role_changes,
    role_contents,
)
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.role_contents import ACTIONS, CHANGES, EDITABLE, NOBODY, STATUS_ACTIONS
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import (
    INSERT,
    UPDATE,
    Entry,
    approval,
    authorize,
    names,
    row_key,
)
from crewhub_loops.ids import new_id

log = logging.getLogger(__name__)

AUDIT = "project-access.contents"
MANAGE = approval("project.manage_access")
UNCERTAIN = "This can give people back what was taken away. We cannot show for whom."
_RANK = {"deny": 0, "conditional": 1, "allow": 2}
_STANDARD = {role.id: role for role in ROLES}
_AGENT_KINDS = ("agent", "designated_lead", "operator", "router")

# What crewhub still does itself under a rule, because somebody did something else they may do, and
# what is made directly in the status (`>` before the change). The page has the words.
STILL_HAPPENS: dict[str, tuple[str, ...]] = {
    "move:backlog>planned:open": ("milestone_handed_off",),
    "move:planned>backlog:open": ("handoff_withdrawn",),
    "move:backlog>in_progress:open": ("release_ticket_made",),
    "move:in_progress>review:open": ("deploy_done", "release_published"),
    "move:backlog>review:open": ("release_published",),
    "move:planned>review:open": ("release_published",),
    "move:done>review:open": ("release_published",),
    "move:review>in_progress:open": ("answer_on_review",),
}


_Sides = Mapping[str, tuple[check.Outcome, check.Outcome]]


@dataclass(frozen=True)
class Wanted:
    """`roles`: only what is touched. `rules`: None leaves them; otherwise the whole list.
    `made_from`: the `contentsRevision` of the page the choice was made on. Whole lists are sent, so
    a choice made on an older page would silently undo what somebody else saved since."""

    roles: Mapping[str, Sequence[str] | None]
    rules: Mapping[str, str] | None
    made_from: int

    @property
    def only_back(self) -> bool:
        return not self.rules and all(actions is None for actions in self.roles.values())


@dataclass(frozen=True)
class _Facts:
    """Everything the preview depends on, as plain values that can be compared."""

    project_id: str
    slug: str
    closed: str | None
    closed_reason: str | None
    state: str
    in_force: bool | None
    revision: int
    contents_revision: int
    restriction_seq: int
    stored: role_contents.Stored
    project: model.Project | None  # None: the accounts cannot be compared
    names: tuple[tuple[str, str], ...]


def _contents_revision(revisions: Sequence[project_access.Revision]) -> int:
    """The last revision that changed contents or rules, 0 for none. A role that somebody gets or
    loses makes a revision too, but no page of contents old."""
    return max((r.revision for r in revisions if r.plan_kind == "definition"), default=0)


def _facts(reader: Reader, slug: str, actor: Principal) -> _Facts:
    plugin_permissions.require_session(reader, actor)
    agent_access.require_human_admin(reader, actor.id)
    row = get_project(reader, slug)
    project_id = str(row["id"])
    closed = role_changes._not_here(row, role_changes._first_version(reader, project_id))
    try:
        project = project_access_standing.one_project(reader, project_id)
    except (ValueError, sqlite3.Error):
        log.exception("The accounts of project %s cannot be compared", project_id)
        project = None
    revisions = project_access.revisions(reader, project_id)
    return _Facts(
        project_id,
        str(row["slug"]),
        None if closed is None else closed.message,
        None if closed is None else str((closed.detail or {})["reason"]),
        project_access.stored_state(reader),
        project_access.in_force(reader),
        revisions[-1].revision if revisions else 0,
        _contents_revision(revisions),
        project_access.last_restriction_seq(reader),
        role_contents.stored(reader, project_id),
        project,
        tuple(
            (str(r["id"]), str(r["display_name"]))
            for r in reader.query("SELECT id, display_name FROM principals ORDER BY id")
        ),
    )


def _holders(role: str) -> tuple[str, ...]:
    """The kinds of account that can have the role, by what they are or by a gift."""
    by_hand = role_changes.MAY_HOLD.get(role, ())
    return tuple(
        kind
        for kind in ("member", *_AGENT_KINDS)
        if any(r.id == role for r in roles_for(kind, member=True, admin_right=True))
        or ("person" if kind == "member" else "agent") in by_hand
    )


def _may_gain(role: str) -> tuple[str, ...]:
    """The actions that mean something in this role: some holder can really use them."""
    kinds = _holders(role)
    return tuple(
        action.id
        for action in catalogue.ACTIONS
        if action.id in ACTIONS
        and (
            action.id in _STANDARD[role].actions
            or (
                action.status != "planned"
                and any(check.decide(action.id, (kind,)).outcome != "deny" for kind in kinds)
            )
        )
    )


def _refuse(reason: str, text: str, **more: str) -> ApiError:
    return ApiError("validation_error", text, {"reason": reason, **more})


def _next(facts: _Facts, wanted: Wanted) -> role_contents.Stored:
    """The rows as they will stand, or a refusal in a sentence."""
    if facts.closed is not None and not wanted.only_back:
        raise ApiError("conflict", facts.closed, {"reason": facts.closed_reason})
    old = facts.stored
    known = {role for role, _ in old.actions} | old.own
    own, actions = set(old.own - wanted.roles.keys()), set(old.actions)
    for role, given in wanted.roles.items():
        if role not in EDITABLE and not (given is None and role in known):
            raise _refuse("role_locked", f"What the role {role} contains is not changed", role=role)
        actions = {(r, a) for r, a in actions if r != role}
        if given is None:
            continue
        may = _may_gain(role)
        had = {a for r, a in old.actions if r == role and role in old.own}
        for action in given:
            if action not in ACTIONS:
                raise _refuse(
                    "action_locked", f"The action {action} is not changed in a role", action=action
                )
            if action not in may and action not in had:
                raise _refuse(
                    "action_unusable",
                    f"Nobody who can have the role {role} could use {action}",
                    action=action,
                    role=role,
                )
        own.add(role)
        actions |= {(role, action) for action in given}
    rules = old.rules
    if wanted.rules is not None:
        for change, action in wanted.rules.items():
            if change not in CHANGES:
                raise _refuse("change_locked", f"{change} has no rule of its own", change=change)
            if action not in STATUS_ACTIONS | {NOBODY}:
                raise _refuse("rule_unknown", f"A status rule cannot ask for {action}")
        # a rule that says the standard is no rule; an unknown one stays until all go back
        left = {(c, a) for c, a in old.rules if c not in CHANGES} if wanted.rules else set()
        rules = frozenset(left | {(c, a) for c, a in wanted.rules.items() if a != CHANGES[c]})
    new = role_contents.Stored(frozenset(own), frozenset(actions), rules)
    if new == old:
        raise ApiError("conflict", "This changes nothing", {"reason": "nothing_changes"})
    return new


def _lines(who: model.PrincipalPreview) -> tuple[_Sides, _Sides]:
    """Per action, and per status change, what this account may do now and after."""
    actions: _Sides = {
        r.id: (r.current, r.proposed)
        for r in who.actions
        if not r.planned and catalogue.action(r.id).scope == catalogue.PROJECT
    }
    return actions, model.status_changes(who)


def _changed(lines: _Sides) -> list[dict[str, str]]:
    return [
        {"id": key, "now": now, "after": after}
        for key, (now, after) in lines.items()
        if now != after
    ]


def _side(rows: list[dict[str, str]], sign: int) -> list[str]:
    return [r["id"] for r in rows if (_RANK[r["after"]] - _RANK[r["now"]]) * sign > 0]


def _compare(
    facts: _Facts, new: role_contents.Stored, owner_user_id: str | None
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Every account that gains or loses, and what nobody who is on can do any more. As when the
    roles are in force. An account that is off counts as on, or its loss would not show."""
    assert facts.project is not None  # noqa: S101 - the caller looked
    project = replace(
        facts.project,
        archived=False,
        standings=tuple(replace(s, enabled=True) for s in facts.project.standings),
        proposed_contents=role_contents.made(new),
    )
    on = {s.principal.id for s in facts.project.standings if s.enabled}
    kinds = {s.principal.id: role_changes._holder(s) for s in facts.project.standings}
    names = dict(facts.names)
    seen = model.preview("active", (project,), owner_id=owner_user_id)[0]
    accounts = []
    could: dict[str, dict[str, list[int]]] = {"actions": {}, "transitions": {}}
    for who in seen.principals:
        lines = dict(zip(could, _lines(who), strict=True))
        if who.principal_id in on:
            for part, found in lines.items():
                for key, (now, after) in found.items():
                    best = could[part].setdefault(key, [0, 0])
                    best[0], best[1] = max(best[0], _RANK[now]), max(best[1], _RANK[after])
        rows = {part: _changed(found) for part, found in lines.items()}
        both = [*rows["actions"], *rows["transitions"]]
        if both:
            accounts.append(
                {
                    "id": who.principal_id,
                    "displayName": names.get(who.principal_id, who.principal_id),
                    "kind": kinds[who.principal_id],
                    "disabled": who.principal_id not in on,
                    **rows,
                    "gains": _side(both, 1),
                    "loses": _side(both, -1),
                }
            )
    nobody = {
        part: [key for key, (now, after) in found.items() if now and not after]
        for part, found in could.items()
    }
    return accounts, nobody


def _show(
    facts: _Facts, wanted: Wanted, actor: Principal, owner_user_id: str | None
) -> dict[str, Any]:
    if wanted.made_from != facts.contents_revision:
        raise ApiError(
            "stale",
            "Somebody changed what the roles may do here in the meantime. Look at it again, and"
            " then make your choice",
            {"reason": "contents_changed"},
        )
    new = _next(facts, wanted)
    accounts: list[dict[str, Any]] | None = None
    nobody: dict[str, list[str]] = {"actions": [], "transitions": []}
    if facts.project is not None:
        try:
            accounts, nobody = _compare(facts, new, owner_user_id)
        except ValueError:
            log.exception("The accounts of project %s cannot be compared", facts.project_id)
    if accounts is None and not wanted.only_back:
        raise ApiError(
            "conflict",
            "What this would change for each account is unavailable, so only going back to the"
            " standard is possible",
            {"reason": "unavailable"},
        )
    body: dict[str, Any] = {
        "projectId": facts.project_id,
        "slug": facts.slug,
        "state": facts.state,
        "inForce": facts.in_force,
        "roles": {role: None if a is None else sorted(set(a)) for role, a in wanted.roles.items()},
        "rules": None if wanted.rules is None else dict(sorted(wanted.rules.items())),
        "warning": UNCERTAIN if accounts is None else None,
        "accounts": None
        if accounts is None
        else [{**a, "yourself": a["id"] == actor.id} for a in accounts],
        "unchanged": None
        if accounts is None or facts.project is None
        else len(facts.project.standings) - len(accounts),
        "nobody": nobody,
        "stillHappens": [
            {"change": change, "what": what}
            for change, _ in sorted(new.rules - facts.stored.rules)
            for what in STILL_HAPPENS.get(change, ())
        ],
    }
    hashed = {**body, "revision": facts.revision, "restrictionSeq": facts.restriction_seq}
    digest = hashlib.sha256(json.dumps(hashed, sort_keys=True, separators=(",", ":")).encode())
    return {**body, "hash": digest.hexdigest()}


def preview(
    db: Database, slug: str, wanted: Wanted, *, actor: Principal, owner_user_id: str | None
) -> dict[str, Any]:
    with db.reading() as reader:
        facts = _facts(reader, slug, actor)
    return _show(facts, wanted, actor, owner_user_id)


def apply(
    db: Database,
    bus: Bus | None,
    slug: str,
    wanted: Wanted,
    *,
    actor: Principal,
    session: str,
    owner_user_id: str | None,
    reason: str,
    accept_nobody: bool,
    expected_hash: str,
) -> dict[str, Any]:
    stale = ApiError(
        "stale", "Something changed since the preview: look at it again", {"reason": "stale"}
    )
    with db.reading() as reader:
        facts = _facts(reader, slug, actor)
    shown = _show(facts, wanted, actor, owner_user_id)
    if shown["hash"] != expected_hash:
        raise stale
    if any(shown["nobody"].values()) and not accept_nobody:
        raise ApiError(
            "conflict",
            "After this nobody can do some things any more. Say yes to that first",
            {"reason": "nobody"},
        )
    new, operation_id = _next(facts, wanted), new_id("op_")
    try:
        with write_tx(db, bus) as tx:
            tx.assert_not_frozen(actor.id)
            if session_alive(tx.conn, session, actor.id) is None:
                raise ApiError(
                    "unauthenticated", "Your session has ended: sign in again",
                    {"reason": "session"},
                )  # fmt: skip
            if _facts(tx, slug, actor) != facts:
                raise stale
            revision = restriction._revise(
                tx, facts.project_id, actor.id, operation_id, "definition", actor.id, (), (),
                note=reason, action=MANAGE,
            )  # fmt: skip
            _write(tx, facts, new, set(wanted.roles), revision)
            if role_contents.stored(tx, facts.project_id) != new:
                raise _not_saved()
            audit.record(
                tx,
                actor_id=actor.id,
                action=AUDIT,
                target_id=facts.project_id,
                outcome="standard" if wanted.only_back else "own",
                evidence={
                    "projectSlug": facts.slug,
                    "roles": sorted(wanted.roles),
                    "rules": wanted.rules is not None,
                    "revision": revision,
                    "operation": operation_id,
                    "nobody": any(shown["nobody"].values()),
                    "state": facts.state,
                },
            )
    except sqlite3.IntegrityError as fault:
        log.exception("The roles of project %s could not be saved", facts.project_id)
        raise _not_saved() from fault
    return {
        "operationId": operation_id,
        "revision": revision,
        "inForce": shown["inForce"],
    }


def _not_saved() -> ApiError:
    return ApiError(
        "conflict",
        "The contents could not be saved, and nothing was changed. Put the role back to the"
        " standard and try again",
        {"reason": "not_saved"},
    )


def _rows(
    tx: Tx, facts: _Facts, new: role_contents.Stored, roles: set[str], revision: int
) -> tuple[Entry, ...]:
    """The rows this save ends and the rows it makes, each by its whole key."""
    project_id, old = facts.project_id, facts.stored
    ends = frozenset({"to_rev"})
    rows: list[Entry] = []
    for r in tx.query(
        "SELECT role, action, from_rev FROM project_own_role_actions"
        " WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    ):
        if r["role"] in roles:
            key = row_key(tx, "project_own_role_actions", **dict(r))
            rows.append(Entry("project_own_role_actions", UPDATE, project_id, key, ends))
    for r in tx.query(
        "SELECT role, from_rev FROM project_own_roles WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    ):
        if r["role"] in roles & (old.own - new.own):
            key = row_key(tx, "project_own_roles", **dict(r))
            rows.append(Entry("project_own_roles", UPDATE, project_id, key, ends))
    for r in tx.query(
        "SELECT change, action, from_rev FROM project_status_rules"
        " WHERE project_id = ? AND to_rev IS NULL",
        (project_id,),
    ):
        if (r["change"], r["action"]) in old.rules - new.rules:
            key = row_key(tx, "project_status_rules", change=r["change"], from_rev=r["from_rev"])
            rows.append(Entry("project_status_rules", UPDATE, project_id, key, ends))
    for role in roles & (new.own - old.own):
        key = row_key(tx, "project_own_roles", role=role, from_rev=revision)
        rows.append(Entry("project_own_roles", INSERT, project_id, key))
    for role, action in new.actions:
        if role in roles:
            key = row_key(
                tx, "project_own_role_actions", role=role, action=action, from_rev=revision
            )
            rows.append(Entry("project_own_role_actions", INSERT, project_id, key))
    for change, action in new.rules - old.rules:
        key = row_key(tx, "project_status_rules", change=change, from_rev=revision)
        rows.append(Entry("project_status_rules", INSERT, project_id, key, value=action))
    return tuple(rows)


def _write(
    tx: Tx, facts: _Facts, new: role_contents.Stored, roles: set[str], revision: int
) -> None:
    """Every named role ends ALL its live actions here, and only then gets the new ones: an action
    that stayed behind would otherwise count again, or stop the same one from coming back."""
    project_id, old = facts.project_id, facts.stored
    named: tuple[Entry, ...] = ()
    if tx.write_journal_on:
        named = names(
            tx, "contents of the roles", lambda: _rows(tx, facts, new, roles, revision), ()
        )
    with authorize(tx, MANAGE, named):
        for role in sorted(roles):
            tx.execute(
                "UPDATE project_own_role_actions SET to_rev = ?"
                " WHERE project_id = ? AND role = ? AND to_rev IS NULL",
                (revision, project_id, role),
            )
            if role in old.own - new.own:
                tx.execute(
                    "UPDATE project_own_roles SET to_rev = ?"
                    " WHERE project_id = ? AND role = ? AND to_rev IS NULL",
                    (revision, project_id, role),
                )
            if role in new.own - old.own:
                tx.execute(
                    "INSERT INTO project_own_roles (project_id, role, from_rev) VALUES (?, ?, ?)",
                    (project_id, role, revision),
                )
            for action in sorted(a for r, a in new.actions if r == role):
                tx.execute(
                    "INSERT INTO project_own_role_actions (project_id, role, action, from_rev)"
                    " VALUES (?, ?, ?, ?)",
                    (project_id, role, action, revision),
                )
        for change, _ in sorted(old.rules - new.rules):
            tx.execute(
                "UPDATE project_status_rules SET to_rev = ?"
                " WHERE project_id = ? AND change = ? AND to_rev IS NULL",
                (revision, project_id, change),
            )
        for change, action in sorted(new.rules - old.rules):
            tx.execute(
                "INSERT INTO project_status_rules (project_id, change, action, from_rev)"
                " VALUES (?, ?, ?, ?)",
                (project_id, change, action, revision),
            )


def overview(reader: Reader, slug: str, *, actor: Principal) -> dict[str, Any]:
    """For the page: every role with what it contains here, the status changes with what each
    needs, and what may be changed. The history stands with the roles (`role_changes.overview`)."""
    plugin_permissions.require_session(reader, actor)
    agent_access.require_human_admin(reader, actor.id)
    row = get_project(reader, slug)
    project_id = str(row["id"])
    closed = role_changes._not_here(row, role_changes._first_version(reader, project_id))
    stored = role_contents.stored(reader, project_id)
    now = role_contents.read(reader, project_id)
    rules, state = dict(now.rules), project_access.stored_state(reader)
    return {
        "projectId": project_id,
        "slug": slug,
        "state": state,
        "inForce": project_access.in_force(reader),
        "closed": None if closed is None else closed.message,
        "contentsRevision": _contents_revision(project_access.revisions(reader, project_id)),
        "actions": [
            {"id": a.id, "name": a.name, "summary": a.summary, "more": a.more}
            for a in catalogue.ACTIONS
            if any(a.id in role.actions for role in now.roles) or a.id in ACTIONS
        ],
        "roles": [
            {
                "id": role.id,
                "summary": role.summary,
                "canChange": role.id in EDITABLE,
                "own": role.id in EDITABLE & stored.own,
                "actions": sorted(role.actions & ACTIONS),
                "locked": sorted(role.actions - ACTIONS),
                "standard": sorted(_STANDARD[role.id].actions & ACTIONS),
                "mayContain": list(_may_gain(role.id)) if role.id in EDITABLE else [],
            }
            for role in now.roles
        ],
        "transitions": [
            {
                "id": key,
                "from": before,
                "to": after,
                "effect": effect,
                "standard": action,
                "needs": rules.get(key, action),
                "own": key in rules,
                "canChange": key in CHANGES,
            }
            for (before, after, effect), action in MOVES.items()
            for key in (f"move:{before}>{after}:{effect}",)
        ],
        "ruleActions": sorted(STATUS_ACTIONS),
        "unknown": [
            {"what": u.what, "name": u.name, "within": u.within}
            for u in role_contents.unknown(stored)
        ],
    }
