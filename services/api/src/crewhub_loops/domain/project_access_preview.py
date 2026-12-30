"""Read-only comparison of project access from supplied standings and complete role sets.

The catalogue describes an upper bound on access. Conditional and author-only
checks remain conditional where the snapshot cannot decide them. Planned rows compare the
paper rights separately from existing actions. The owner report is advisory.

Before activation, compare catalogue ceilings to the proposed roles. After activation,
compare stored to proposed roles. An omitted proposal uses the seed mapping before seeding
and the stored union thereafter. An explicitly empty proposal removes all project roles.

What a role contains and the status rules are the project's own (`role_contents`), today's and
the proposed ones apart. The rules of today count only once the roles are active.

While the write boundary is on, an agent from outside a project is measured by what that leaves it
(`let_in`). Without it, all that such an agent may do by the catalogue counts as a loss.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Literal

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check as check
from crewhub_loops.auth import permission_roles as roles
from crewhub_loops.auth import permission_transitions as transitions
from crewhub_loops.domain import let_in, role_contents
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.project_access_triage import is_triage_lead

if TYPE_CHECKING:
    from crewhub_loops.auth.deps import Principal


@dataclass(frozen=True)
class Standing:
    principal: Principal = field(repr=False)
    enabled: bool
    member: bool
    admin_right: bool
    external: bool = False
    installation_lead: bool = False
    owns_milestone: bool = False  # in this project, in any state


@dataclass(frozen=True, order=True)
class Grant:
    principal_id: str
    role: str
    source: str


@dataclass(frozen=True)
class Project:
    project_id: str
    archived: bool
    lead_id: str | None
    standings: tuple[Standing, ...]
    live_roles: tuple[access.RoleRow, ...] | None
    proposal: tuple[Grant, ...] | None = None
    contents: role_contents.Contents = role_contents.STANDARD
    proposed_contents: role_contents.Contents | None = None  # None: they stay as they are


_RANK = {"deny": 0, "conditional": 1, "allow": 2}


@dataclass(frozen=True, slots=True)
class Comparison:
    id: str
    actions: tuple[str, ...]
    current: check.Outcome
    proposed: check.Outcome
    planned: bool
    rule_key: str | None = None
    # A road with no old rule to compare with: the project roles decide it from its first day
    new: bool = False

    @property
    def delta(self) -> Literal["gain", "loss", "same"]:
        if self.current == self.proposed:
            return "same"
        return "gain" if _RANK[self.current] < _RANK[self.proposed] else "loss"


@dataclass(frozen=True)
class PrincipalPreview:
    principal_id: str
    kinds: tuple[str, ...]
    owner: bool
    enabled: bool
    member: bool
    admin_right: bool
    stored: tuple[Grant, ...]
    proposed: tuple[Grant, ...]
    actions: tuple[Comparison, ...]
    transitions: tuple[Comparison, ...]
    retained_actions: tuple[str, ...] = ()


# Two ways to put a ticket straight into a status ask one right of their own, and not the right of
# the move there. A rule of the project for that move is asked beside it (`status_rules`).
BESIDE: dict[str, tuple[str, str]] = {
    "intake:admit_planned": ("intake.admit", "move:backlog>planned:open"),
    "create:done": ("ticket.create_done", "move:backlog>done:plain"),
}


def status_changes(who: PrincipalPreview) -> dict[str, tuple[check.Outcome, check.Outcome]]:
    """Per status change that can have a rule: what this account may do now and after. Several
    requests make the same change; the one that gets furthest counts. And each way of `BESIDE` whose
    own right does not say it all."""
    own = {row.id: (row.current, row.proposed) for row in who.actions}
    found: dict[str, tuple[check.Outcome, check.Outcome]] = {}
    for row in who.transitions:
        key = row.rule_key
        if key in BESIDE and (row.current, row.proposed) != own[BESIDE[key][0]]:
            found[key] = (row.current, row.proposed)
        if key is not None and key in role_contents.CHANGES:
            now, after = found.get(key, ("deny", "deny"))
            found[key] = (
                max(now, row.current, key=_RANK.__getitem__),
                max(after, row.proposed, key=_RANK.__getitem__),
            )
    return found


@dataclass(frozen=True)
class ProjectPreview:
    project_id: str
    archived: bool
    state: access.State
    basis: Literal["mapping", "stored", "proposal", "retention"]
    principals: tuple[PrincipalPreview, ...]


_ROLES = {r.id for r in roles.ROLES}
_EXPLICIT = {r.id for r in roles.EXPLICIT_ONLY_ROLES}
_OWNER_ACTIONS = {
    "project.image",
    "project.members_add",
    "project.links",
    "project.first_roles",
    "deploy.manage",
    "settings.global_feature",
    "settings.assistant",
    "settings.instance_brand",
}


# An optional comparison of the specific losses under review. This is deliberately
# independent of the catalogue so that any future, unrelated loss remains visible.
_WORK = frozenset(
    {
        "ticket.move_plan",
        "ticket.reorder",
        "ticket.reopen",
        "card.ask",
        "card.withdraw",
        "automation.propose",
        "release.edit",
        "release.publish",
    }
)
_ADMIN_RIGHT = frozenset(
    {"project.configure", "project.repos", "project.labels", "milestone.admin"}
)


def mapped_grants(actor: Standing, kinds: tuple[str, ...]) -> tuple[Grant, ...]:
    """The same standard mapping for an initial preview and later changes of standing."""
    source = "standard" if actor.principal.kind == "user" else "legacy"
    return tuple(
        sorted(
            {
                Grant(actor.principal.id, role.id, source)
                for kind in kinds
                for role in roles.roles_for(
                    kind,
                    member=actor.member or "designated_lead" in kinds,
                    admin_right=actor.admin_right and not actor.installation_lead,
                )
            }
        )
    )


def _held(
    grants: tuple[Grant, ...],
    kinds: tuple[str, ...],
    actor: Standing,
    contents: role_contents.Contents,
) -> tuple[roles.Role, ...]:
    """Union live sources once, retaining the individual sources on the preview."""
    for grant in grants:
        if grant.role not in _ROLES:
            raise ValueError("Unknown project role")
        if grant.source not in {"standard", "legacy", "conversion", "admin", "auto"}:
            raise ValueError("Unknown grant source")
        if grant.source == "auto" and grant.role != roles.LEAD_TRIAGE.id:
            raise ValueError("Only lead triage can be automatic")
        if grant.role == roles.LEAD_TRIAGE.id and not is_triage_lead(actor, kinds):
            raise ValueError("Lead triage requires the designated lead")
        if grant.role in _EXPLICIT and grant.source not in {"admin", "auto"}:
            raise ValueError("An explicit-only role has no explicit source")
        if "intake_person" in kinds and grant.role != roles.INTAKE.id:
            raise ValueError("A restricted person can only hold Intake")
    own = {role.id: role for role in contents.roles}
    return tuple(own[name] for name in sorted({g.role for g in grants}))


def _blocked(actor: Standing, action: catalogue.Action, project: Project, *, owner: bool) -> bool:
    # Preserve the standing gates that are independent of role selection. Do not turn
    # conditional ticket, delegation or authorship checks into unconditional allows.
    if not actor.enabled:
        return True
    p = actor.principal
    # report_export.require_member uses get_project, including archived projects.
    if action.id == "project.reports_export":
        return p.kind == "agent" and not (actor.member or p.operator or p.id == project.lead_id)
    if project.archived and action.scope == catalogue.PROJECT:
        return True
    if p.kind == "user":
        return action.id in _OWNER_ACTIONS and not owner
    if action.id == "automation.propose":
        return (
            actor.external
            or p.via != "key"
            or p.key_scope != "agent"
            or p.agent_role != "lead"
            or not (actor.member or p.id == project.lead_id)
        )
    # A project admin right may be global or project-specific. It does nothing for the installation
    # lead: its ordinary key is always refused here, and its admin key needs a confirmed request.
    if action.id in _ADMIN_RIGHT and p.kind == "agent" and p.key_scope == "agent":
        return actor.installation_lead or not actor.admin_right
    return False


def _edges(
    rows: dict[str, Comparison],
    before: dict[str, check.Outcome],
    after: dict[str, check.Outcome],
    *,
    human: bool,
) -> tuple[Comparison, ...]:
    """`before` and `after`: the outcome of each change that has a rule of its own."""

    def edge(key: str, actions: tuple[str, ...], rule: str, blocked: bool = False) -> Comparison:
        required = [rows[a] for a in actions]
        current = min((r.current for r in required), key=_RANK.__getitem__)
        proposed = min((r.proposed for r in required), key=_RANK.__getitem__)
        return Comparison(
            key,
            actions,
            "deny" if blocked else before.get(rule, current),
            "deny" if blocked else after.get(rule, proposed),
            any(r.planned for r in required),
            rule,
            any(r.new for r in required),
        )

    # board.move_ticket requires a person to enter or reorder Done or undo a rejection.
    moves = (
        edge(
            e.id,
            e.actions,
            e.rule_key,
            not human and (e.to_status == "done" or e.stored == transitions.REJECTED),
        )
        for e in transitions.EDGE_TABLE
        if e.id not in BESIDE  # that one stands below, with the rule of the move beside it
    )

    def beside(key: str, actions: tuple[str, ...]) -> Comparison:
        row = edge(key, actions, key)
        if key not in BESIDE:
            return row
        rule = BESIDE[key][1]
        return replace(
            row,
            current=min(row.current, before.get(rule, row.current), key=_RANK.__getitem__),
            proposed=min(row.proposed, after.get(rule, row.proposed), key=_RANK.__getitem__),
        )

    return (
        *moves,
        edge("ready", transitions.READY, "ready"),
        *(beside(f"intake:{name}", actions) for name, actions in transitions.INTAKE.items()),
        beside("create:done", transitions.CREATIONS["done"]),
    )


@dataclass(frozen=True, slots=True)
class _Inputs:
    """All decision inputs, without project or principal identifiers."""

    kinds: tuple[str, ...]
    live: tuple[roles.Role, ...]
    candidate: tuple[roles.Role, ...]
    active: bool
    human: bool
    retain: bool
    blocked: frozenset[str]
    live_rules: tuple[tuple[str, str], ...]
    candidate_rules: tuple[tuple[str, str], ...]
    outside: bool  # the write boundary decides what this agent may do here
    owns_milestone: bool


@dataclass(frozen=True, slots=True)
class _Decisions:
    actions: tuple[Comparison, ...]
    transitions: tuple[Comparison, ...]
    retained: tuple[str, ...]


def _ruled(
    inputs: _Inputs, rules: tuple[tuple[str, str], ...], held: tuple[roles.Role, ...]
) -> dict[str, check.Outcome]:
    """Per change with a rule of its own, what this account may do."""
    named = dict(rules)
    return {
        change: "deny"
        if {needs, role_contents.CHANGES[change]} & inputs.blocked
        else role_contents.decide_change(change, named, inputs.kinds, lambda _: held).outcome
        for change, needs in rules
    }


def _decisions(inputs: _Inputs) -> _Decisions:
    kinds, live, candidate = inputs.kinds, inputs.live, inputs.candidate
    retained_roles = candidate
    if inputs.retain:
        retained_roles = (*candidate, roles.Role("agent_work", "Retain existing work", _WORK))
    retained = []
    rows: dict[str, Comparison] = {}
    left = let_in.left(owns_milestone=inputs.owns_milestone) if inputs.outside else {}
    for action in catalogue.ACTIONS:
        current: check.Outcome = "deny"
        proposed: check.Outcome = "deny"
        if action.id not in inputs.blocked:
            current = (
                check.decide_by_roles(action.id, kinds, lambda _: live)
                if inputs.active
                else check.decide(action.id, kinds)
            ).outcome
            proposed = check.decide_by_roles(action.id, kinds, lambda _: candidate).outcome
            if (
                retained_roles != candidate
                and action.id in _WORK
                and action.status == "existing"
                and action.scope == catalogue.PROJECT
                and action.id not in roles.EXPLICIT_ONLY_ACTIONS
            ):
                alternative = check.decide_by_roles(
                    action.id, kinds, lambda _: retained_roles
                ).outcome
                if alternative != proposed:
                    retained.append(action.id)
                    proposed = alternative
            if (limit := left.get(action.id)) is not None:
                current = min(
                    current, "conditional" if limit.now else "deny", key=_RANK.__getitem__
                )
                if limit.after:  # never more than it may do today
                    proposed = max(proposed, current, key=_RANK.__getitem__)
        rows[action.id] = Comparison(
            action.id,
            (action.id,),
            current,
            proposed,
            action.status == "planned",
            new=action.status == "by_roles",
        )
    edges = _edges(
        rows,
        _ruled(inputs, inputs.live_rules, live) if inputs.active else {},
        _ruled(inputs, inputs.candidate_rules, retained_roles),
        human=inputs.human,
    )
    return _Decisions(tuple(rows.values()), edges, tuple(retained))


def _principal(
    project: Project,
    actor: Standing,
    state: access.State,
    owner_id: str | None,
    stored: tuple[Grant, ...],
    proposal: tuple[Grant, ...] | None,
    retain_agent_work: bool,
    boundary_on: bool,
    evaluate: Callable[[_Inputs], _Decisions],
) -> PrincipalPreview:
    p = actor.principal
    if not all(
        isinstance(v, bool)
        for v in (
            actor.enabled,
            actor.member,
            actor.admin_right,
            actor.external,
            actor.installation_lead,
            actor.owns_milestone,
        )
    ):
        raise ValueError("Incomplete standing")
    if p.id == project.lead_id and p.kind != "agent":
        raise ValueError("The designated lead must be an agent")
    if p.kind == "user" and (p.role is None or (p.restricted and p.role == "admin")):
        raise ValueError("Missing or inconsistent user standing")
    if p.id == owner_id and (p.kind != "user" or p.role != "admin"):
        raise ValueError("The owner must be an administrator")
    owner = p.id == owner_id and actor.enabled and p.via == "session"
    kinds = check.caller_kinds(p, designated_lead=p.id == project.lead_id)
    if proposal is None:
        proposal = mapped_grants(actor, kinds) if state == "unseeded" else stored
    after = project.contents if project.proposed_contents is None else project.proposed_contents
    live = _held(stored, kinds, actor, project.contents)
    candidate = _held(proposal, kinds, actor, after)
    # Simulate the named work only for an ordinary mapping, including an exact
    # first revision checked offline. Explicit proposals and stored grants stay unchanged.
    working_agent = bool(set(kinds) & {"router", "designated_lead", "operator"}) or (
        kinds == ("agent",) and actor.member
    )
    # Before the first roles exist, an account that is off and an archived project count as if they
    # were on: what they would miss when they come back is a loss too, and must show now.
    awake, open_ = actor, project
    if state == "unseeded":
        awake, open_ = replace(actor, enabled=True), replace(project, archived=False)
    comparisons = evaluate(
        _Inputs(
            kinds,
            live,
            candidate,
            state == "active",
            p.kind == "user",
            retain_agent_work and working_agent,
            frozenset(a.id for a in catalogue.ACTIONS if _blocked(awake, a, open_, owner=owner)),
            project.contents.rules,
            after.rules,
            # no member, not the lead and no operator: the three that `write_boundary.judge` lets
            # pass. With the roles active they decide on both sides, and no ties are compared.
            boundary_on and state != "active" and kinds == ("agent",) and not actor.member,
            actor.owns_milestone,
        )
    )
    return PrincipalPreview(
        p.id,
        kinds,
        owner,
        actor.enabled,
        actor.member,
        actor.admin_right,
        stored,
        proposal,
        comparisons.actions,
        comparisons.transitions,
        comparisons.retained,
    )


def _index(grants: tuple[Grant, ...], ids: set[str]) -> dict[str, tuple[Grant, ...]]:
    if len(set(grants)) != len(grants):
        raise ValueError("Duplicate live role source")
    result: dict[str, list[Grant]] = {}
    for grant in sorted(grants):
        if grant.principal_id not in ids:
            raise ValueError("Missing principal standing for a project grant")
        result.setdefault(grant.principal_id, []).append(grant)
    return {key: tuple(value) for key, value in result.items()}


def preview(
    state: access.State,
    projects: tuple[Project, ...],
    *,
    owner_id: str | None,
    retain_agent_work: bool = False,
    boundary_on: bool = False,
) -> tuple[ProjectPreview, ...]:
    """Reject incomplete snapshots rather than interpreting missing data as an empty policy."""
    if retain_agent_work and state != "unseeded":
        raise ValueError("Retention requires an unseeded mapping")
    if retain_agent_work and any(p.proposal is not None for p in projects):
        raise ValueError("Retention cannot replace an explicit proposal")
    return _compare(state, projects, owner_id, retain_agent_work, boundary_on)


def initial_work_preview(
    state: access.State,
    projects: tuple[Project, ...],
    *,
    owner_id: str,
    revisions: dict[str, int | None],
    boundary_on: bool = False,
) -> tuple[ProjectPreview, ...]:
    """Offline alternative for complete first revisions that still match today's mapping."""
    if state != "seeded" or not projects or revisions.keys() != {p.project_id for p in projects}:
        raise ValueError("Expected a complete dormant project snapshot")
    for project in projects:
        revision = revisions[project.project_id]
        if (
            type(revision) is not int
            or revision != 1
            or project.proposal is not None
            or not project.lead_id
            or not project.live_roles
        ):
            raise ValueError("Expected the original project mapping")
        # Compare every source before the union in _held. A missing grant for a second
        # principal must invalidate the whole comparison, even on a later page.
        expected = tuple(
            grant
            for actor in sorted(project.standings, key=lambda a: a.principal.id)
            for grant in mapped_grants(
                actor,
                check.caller_kinds(
                    actor.principal, designated_lead=actor.principal.id == project.lead_id
                ),
            )
        )
        actual = tuple(sorted(Grant(r.principal_id, r.role, r.source) for r in project.live_roles))
        if actual != expected or any(
            type(r.from_rev) is not int or r.from_rev != 1 for r in project.live_roles
        ):
            raise ValueError("Stored rows differ from the original project mapping")
    return _compare(state, projects, owner_id, True, boundary_on)


def _compare(
    state: access.State,
    projects: tuple[Project, ...],
    owner_id: str | None,
    retain_agent_work: bool,
    boundary_on: bool,
) -> tuple[ProjectPreview, ...]:
    if state not in access.STATES:
        raise ValueError("Unknown project access state")
    if len({p.project_id for p in projects}) != len(projects):
        raise ValueError("Duplicate project")
    # Share immutable comparisons for identical facts in this snapshot only.
    # Never carry a caller, a permission decision or an old role definition across reads.
    evaluate = lru_cache(maxsize=256)(_decisions)
    result = []
    for project in sorted(projects, key=lambda x: x.project_id):
        actors = sorted(project.standings, key=lambda a: a.principal.id)
        ids = {a.principal.id for a in actors}
        if not project.project_id or "" in ids or len(ids) != len(actors):
            raise ValueError("Missing or duplicate identifier")
        if not isinstance(project.archived, bool):
            raise ValueError("Missing archive state")
        if owner_id is not None and owner_id not in ids:
            raise ValueError("Missing owner standing")
        if project.lead_id is not None and project.lead_id not in ids:
            raise ValueError("Missing project lead standing")
        if state != "unseeded" and project.live_roles is None:
            raise ValueError("Missing stored project roles")
        if state == "unseeded" and project.live_roles:
            raise ValueError("Unseeded project has stored roles")
        live = _index(
            tuple(Grant(r.principal_id, r.role, r.source) for r in project.live_roles or ()), ids
        )
        policy = None if project.proposal is None else _index(project.proposal, ids)
        result.append(
            ProjectPreview(
                project.project_id,
                project.archived,
                state,
                "retention"
                if retain_agent_work
                else "proposal"
                if policy is not None
                else "mapping"
                if state == "unseeded"
                else "stored",
                tuple(
                    _principal(
                        project,
                        a,
                        state,
                        owner_id,
                        live.get(a.principal.id, ()),
                        None if policy is None else policy.get(a.principal.id, ()),
                        retain_agent_work,
                        boundary_on,
                        evaluate,
                    )
                    for a in actors
                ),
            )
        )
    return tuple(result)
