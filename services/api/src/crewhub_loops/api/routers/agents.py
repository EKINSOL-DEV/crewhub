"""Agents: list (S,K), admin edits and key revocation (PLAN §2, §7a).

Agents Management (CL-41 AG2, PLAN-crewhub-loops-agents §5.1, §5.2): the list carries the fields of
Agents Management and membership can be written (the `agents_admin` switch is gone, CL-70).
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi import Request as HttpRequest
from pydantic import Field

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.auth import AuthDep
from crewhub_loops.api.routers.inventory import agent_lane
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.agents import AgentKeyError, AgentRow
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_admin,
    require_owner_session,
    require_user,
    session_needs_origin,
)
from crewhub_loops.contracts.agents import (
    AgentDetailOut,
    AgentDetailResponse,
    AgentProjects,
    AgentRightOut,
    AgentsDetailResponse,
    ExternalLimitsOut,
    ExternalLimitsRequest,
    LaneAccountRequest,
    LaneModelRequest,
    LanePermissionModeRequest,
    LaneProgramDirOut,
    LaneProgramDirRequest,
    ProfileModelRequest,
    RoleFlagRequest,
)
from crewhub_loops.contracts.auth import (
    AgentKeyOut,
    AgentOut,
    PatchAgentRequest,
)
from crewhub_loops.contracts.common import ProjectRef, Request
from crewhub_loops.contracts.delegations import (
    ConfirmedRequestOut,
    PendingRequestOut,
    PendingRequestsResponse,
    WithdrawnResponse,
)
from crewhub_loops.contracts.images import image_url
from crewhub_loops.contracts.vocab import LanePlacement, ProgramKind
from crewhub_loops.domain import agent_admin, audit, delegations, reader_log
from crewhub_loops.domain import agents as agent_service
from crewhub_loops.domain import models as model_list
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.domain.features import require_owner_ready
from crewhub_loops.domain.history_names import NamesThen
from crewhub_loops.domain.tx import write_tx

MOUNT_ORDER = 220  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "agents.coordinator",
    "agents.create",
    "agents.lead",
    "agents.operator",
    "agents.patch",
    "agents.protected",
    "delegation.confirm",
    "delegation.consume",
    "delegation.decline",
)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-247: what an agent removal took away
    # CL-314: whom an external bot may wake, and its number an hour (before, after)
    "agents.external_limits": {
        "added",
        "from",
        "removed",
        "revision",
        "settledDeliveries",
        "to",
    },
    "agents.remove": {"removed", "revokedKeys", "endedMemberships", "unfinished"},
    "keys.register": {"fingerprint", "scope"},
    "keys.revoke": {"fingerprint", "scope"},
    # CL-330: only the account of a lane changed (the owner's or an operator's narrow write):
    # from which account number to which (null = none named)
    "lanes.account": {"from", "revision", "to"},
    # CL-604: only the model and the effort of a lane changed (the same narrow write): before, after
    "lanes.model": {"from", "fromEffort", "revision", "to", "toEffort"},
    # CL-268: the FIRST lane row of the crewhub lead and of the postman on a database seeded fresh,
    # written with the crewhub lead's admin key (`agents._first_lane_door`): `for` is `self` or
    # `postman`. Closed: no pane, no folder, no path.
    "lanes.first": {"changed", "for", "revision"},
    # CL-574: only the permission mode of a lane changed (the owner's narrow write): from, to
    "lanes.permission_mode": {"from", "revision", "to"},
    # CL-744: only the program's own folder of a codex or opencode lane changed (the same narrow
    # write as `lanes.model`): from which folder to which (null = none: the lane starts as before)
    "lanes.program_dir": {"from", "revision", "to"},
    # CL-235: the lane row the CLI writes after a start (`agents.upsert_lane`).
    "lanes.upsert": {"changed", "revision"},
    "membership.add": {"projectId", "projectSlug"},
    # CL-605: only the model and the effort of a role profile changed (a human admin's narrow
    # write): before, after, the role key and its program (closed words, no free text)
    "profiles.model": {"from", "fromEffort", "kind", "revision", "role", "to", "toEffort"},
    # CL-152: removing an agent hands its open tickets back; what that did goes in the same entry
    "membership.remove": {
        "handed",
        "projectId",
        "projectSlug",
        "settledDeliveries",
        "ticketKeys",
        "unassigned",
        "waitingOnAgent",
    },
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/agents"),
        ("PUT", "/api/agents/crewhub-lead"),
        ("DELETE", "/api/agents/{name}"),
        ("PATCH", "/api/agents/{name}"),
        ("PUT", "/api/agents/{name}/coordinator"),
        ("POST", "/api/agents/{name}/keys"),
        # CL-605: a human admin's session only (the domain refuses every key)
        ("PUT", "/api/agent-profiles/{profile_id}/model"),
        ("PUT", "/api/agents/{name}/lane"),
        ("PUT", "/api/agents/{name}/lane/account"),
        ("PUT", "/api/agents/{name}/lane/model"),  # CL-604: the same road as the account
        ("PUT", "/api/agents/{name}/lane/program-dir"),  # CL-744: the same road as the model
        # CL-574: the owner's session only (the domain refuses everyone else)
        ("PUT", "/api/agents/{name}/lane/permission-mode"),
        ("PUT", "/api/agents/{name}/operator"),
        ("PUT", "/api/agents/{name}/protected"),  # CL-491.2 PR-2c: the owner only
        ("DELETE", "/api/agents/{name}/projects/{slug}"),
        ("PUT", "/api/agents/{name}/projects/{slug}"),
        ("POST", "/api/delegations/{ident}/confirm"),
        ("POST", "/api/delegations/{ident}/decline"),
        ("POST", "/api/delegations/{ident}/withdraw"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/agents"),
    ],
    "probe_read": [
        ("GET", "/api/agents", "team-probe"),
    ],
}
router = APIRouter(prefix="/api")


def agent_out(agent: AgentRow, *, with_keys: bool) -> AgentOut:
    return AgentOut.model_validate(
        {
            "id": agent.id,
            "displayName": agent.display_name,
            "role": agent.role,
            "herdrSession": agent.herdr_session,
            "disabled": agent.disabled,
            "lastSeenAt": agent.last_seen_at,
            "terminal": agent.terminal,
            "keys": (
                [
                    AgentKeyOut(
                        scope=k.scope,  # type: ignore[arg-type]  # `agent` | `admin` from the table
                        fingerprint=k.fingerprint,
                        created_at=k.created_at,
                        revoked_at=k.revoked_at,
                        last_used_at=k.last_used_at,
                    )
                    for k in agent.keys
                ]
                if with_keys
                else None
            ),
        }
    )


def _project_ref(link: agent_service.ProjectLink) -> ProjectRef:
    return ProjectRef(slug=link.slug, key=link.key)


def agent_detail_out(
    agent: AgentRow,
    extras: agent_service.AgentExtras,
    *,
    with_keys: bool,
) -> AgentDetailOut:
    """`agent_out` plus what Agents Management adds. Keys and rights are for admins."""
    return AgentDetailOut(
        **agent_out(agent, with_keys=with_keys).model_dump(),
        is_crewhub_lead=extras.is_crewhub_lead,
        is_coordinator=extras.is_coordinator,
        is_operator=extras.is_operator,
        protected=extras.protected,
        is_launcher=extras.is_launcher,
        is_builder_reader=extras.is_builder_reader,
        successor_id=extras.successor_id,
        external=extras.external,
        reader=extras.reader,
        viewer=extras.viewer,
        external_limits=(
            None
            if extras.external_limits is None
            else ExternalLimitsOut(
                per_hour=extras.external_limits.per_hour, wakes=list(extras.external_limits.wakes)
            )
        ),
        not_picked_up=extras.not_picked_up,
        needs_login_since=extras.needs_login_since,
        image_url=image_url("agent", agent.id, extras.image_id),
        projects=AgentProjects(
            lead=[_project_ref(p) for p in extras.lead],
            member=[_project_ref(p) for p in extras.member],
            member_archived=(
                None
                if extras.member_archived is None
                else [_project_ref(p) for p in extras.member_archived]
            ),
        ),
        lane=None if extras.lane is None else agent_lane(extras.lane),
        rights=(
            None
            if extras.rights is None
            else [
                AgentRightOut(
                    id=r.id,
                    right=r.right,  # type: ignore[arg-type]
                    project=None if r.project is None else _project_ref(r.project),
                    granted_by=r.granted_by,
                    granted_at=r.granted_at,
                )
                for r in extras.rights
            ]
        ),
    )


def _read_sensitive(principal: Principal) -> bool:
    """The read filter shared by GET and every mutation response."""
    return principal.is_admin


@router.get("/agents")
def list_agents(
    principal: Annotated[Principal, Depends(require_user)], service: AuthDep, state: StateDep
) -> dict[str, object]:
    with_keys = _read_sensitive(principal)
    agents = service.keys.list_agents(with_keys=with_keys)
    extras = agent_service.agent_extras(state.db, with_rights=with_keys)
    result = AgentsDetailResponse(
        agents=[
            agent_detail_out(
                a,
                extras.get(a.id, agent_service.AgentExtras()),
                with_keys=with_keys,
            )
            for a in agents
        ],
        lanes_authority="db" if agent_service.lanes_authority(state.db) == "db" else "files",
        agent_home=agent_home()
        if with_keys
        else None,  # the same filter as keys and rights: a human admin
    ).dump()
    return _managed_response(result, state)


def _managed_response(result: dict[str, object], state: StateDep) -> dict[str, object]:
    agents = result.get("agents", [result.get("agent")])
    assert isinstance(agents, list)
    for agent in agents:
        assert isinstance(agent, dict)
        row = state.db.query_one(
            "SELECT revision FROM agents WHERE principal_id = ?", (agent["id"],)
        )
        assert row is not None
        agent["revision"] = row["revision"]
        for key in agent.get("keys") or []:
            key_row = state.db.query_one(
                "SELECT scope FROM agent_keys WHERE fingerprint = ?", (key["fingerprint"],)
            )
            assert key_row is not None
            key["scope"] = key_row["scope"]
    return result


class AgentCreateRequest(Request):
    name: str
    display_name: str
    # Absent only for an external bot (CL-314), which has no herdr session.
    herdr_session: str | None = None
    # CL-314: an agent for a bot on another machine: no lane, no pane, it calls the API over HTTPS
    # with its own key. Set at creation only, by the owner's human session; never patchable.
    external: bool = False
    # CL-313: a READ-ONLY bot: its key opens an exact table of reads (member projects only),
    # paced and logged.
    # Only with `external`, set at creation by the owner, never patchable.
    reader: bool = False
    # L1: a VIEWER: its key opens the installation's reads (projects, board, team, agents, tickets,
    # events and their stream) and never writes; paced and logged like a reader. Only with
    # `external`, never with `reader`, set at creation by the owner, never patchable.
    viewer: bool = False
    # What the agent may do, fixed at creation (there is no patch route): a `lead` takes deliveries
    # and leads workers; a `probe` is a host-side observer (the lane watch) that only posts
    # observations. Nothing else is accepted.
    role: Literal["lead", "probe"] = "lead"


class LeadRequest(Request):
    name: str
    revision: int


@router.post("/agents", status_code=201)
def create_agent(
    body: AgentCreateRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    if body.herdr_session is None and not body.external:
        raise ApiError("validation_error", "herdrSession is required", {"field": "herdrSession"})
    agent_admin.create_agent(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        name=body.name,
        display_name=body.display_name,
        herdr_session=body.herdr_session or "",
        role=body.role,
        external=body.external,
        reader=body.reader,
        viewer=body.viewer,
    )
    return _edited(body.name, principal, service, state)


@router.put("/agents/crewhub-lead")
def set_lead(
    body: LeadRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    agent_admin.set_lead(
        state.db,
        state.bus,
        principal,
        state.settings.owner_user_id,
        name=body.name,
        revision=body.revision,
    )
    return _edited(body.name, principal, service, state)


@router.put("/agents/{name}/coordinator")
def set_coordinator(
    name: str, body: RoleFlagRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    agent_admin.set_agent_flag(
        state.db,
        state.bus,
        principal,
        state.settings.owner_user_id,
        name=name,
        flag="is_coordinator",
        value=body.value,
        revision=body.revision,
    )
    return _edited(name, principal, service, state)


@router.put("/agents/{name}/operator")
def set_operator(
    name: str, body: RoleFlagRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    agent_admin.set_agent_flag(
        state.db,
        state.bus,
        principal,
        state.settings.owner_user_id,
        name=name,
        flag="is_operator",
        value=body.value,
        revision=body.revision,
    )
    return _edited(name, principal, service, state)


@router.put("/agents/{name}/protected")
def set_protected(
    name: str, body: RoleFlagRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    """CL-491.2 PR-2c: the owner marks an agent protected (or not): a delegated write that targets
    it then needs the owner's ticket and click. The owner only, like the coordinator role."""
    agent_admin.set_agent_flag(
        state.db,
        state.bus,
        principal,
        state.settings.owner_user_id,
        name=name,
        flag="protected",
        value=body.value,
        revision=body.revision,
    )
    return _edited(name, principal, service, state)


@router.put("/agents/{name}/external-limits")
def set_external_limits(
    name: str,
    body: ExternalLimitsRequest,
    principal: Annotated[Principal, Depends(require_admin)],
    service: AuthDep,
    state: StateDep,
) -> dict[str, object]:
    """CL-314: whom an external bot may wake and how much it writes in an hour. A person's own
    session: more is the owner's to give, every admin may take away."""
    agent_admin.set_external_limits(
        state.db,
        state.bus,
        principal,
        state.settings.owner_user_id,
        name=name,
        per_hour=body.per_hour,
        wakes=body.wakes,
        revision=body.revision,
    )
    return _edited(name, principal, service, state)


def _edited(
    name: str, principal: Principal, service: AuthDep, state: StateDep
) -> dict[str, object]:
    with_keys = _read_sensitive(principal)
    agent = service.keys.get_agent(name, with_keys=with_keys)
    assert agent is not None
    result = agent_out(agent, with_keys=with_keys).dump()
    revision_row = state.db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert revision_row is not None
    result["revision"] = revision_row["revision"]
    return _managed_response({"agent": result}, state)


@router.patch("/agents/{name}")
def patch_agent(
    name: str, body: PatchAgentRequest, principal: PrincipalDep, service: AuthDep, state: StateDep
) -> dict[str, object]:
    if body.revision is None:
        raise ApiError("revision_required", "Agent revision is required", status=428)
    changes = body.model_dump(exclude_unset=True, exclude={"revision"})
    kept = agent_admin.patch_agent(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        name=name,
        revision=body.revision,
        changes=changes,
    )
    return {**_edited(name, principal, service, state), "stillThere": kept}


class KeyRegisterRequest(Request):
    # the sha256 hex of a key the CALLER made and wrote on its own machine (0400)
    digest: str
    # CL-494 F3: what the dialog believes the agent is (a viewer or not). The server compares it
    # with the stored flag in the write; a bot changed or made again since gets no key.
    # Required for an external bot, so no client path can forget it.
    expect_viewer: bool | None = None


@router.post("/agents/{name}/keys", status_code=201)
def register_key(
    name: str,
    body: KeyRegisterRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    service: AuthDep,
    state: StateDep,
) -> dict[str, str]:
    """CL-235: the owner (an admin) or the crewhub lead (its admin-scope key) registers the DIGEST
    of an agent's key; a scope `agent` key only (an admin key is the crewhub lead's own and has its
    own road). Audited. The CLI that made the key wrote its file and never reads it again.

    A human admin registers as before. The crewhub lead (an agent) may only register the FIRST key
    of a plain lead agent that is not itself and not protected, in one transaction
    (`agents.register_first_key`): a second key for a running agent would be a takeover."""
    if principal.is_human:
        if body.expect_viewer is None and agent_service.is_external(state.db, name):
            raise ApiError(
                "validation_error",
                "say whether the key is for a viewer (expectViewer): an external bot's key is "
                "made only for what the dialog showed",
                {"field": "expectViewer"},
            )
        try:
            fingerprint = service.keys.register_digest(
                name,
                body.digest,
                scope="agent",
                human_session=True,
                expect_viewer=body.expect_viewer,
                made_by=principal.id,  # F1: a viewer key reads the chat of the person who made it
            )
        except AgentKeyError as exc:
            raise ApiError("conflict", str(exc), status=409) from None
        with write_tx(state.db, state.bus) as tx:
            audit.record(
                tx,
                actor_id=principal.id,
                action="keys.register",
                target_id=name,
                evidence={"fingerprint": fingerprint, "scope": "agent"},
                outcome="registered",
            )
    else:  # the crewhub lead: a FIRST key for a plain lead agent only, checked with the insert
        fingerprint = agent_service.register_first_key(
            state.db, state.bus, actor_id=principal.id, name=name, digest=body.digest
        )
    return {"fingerprint": fingerprint}


@router.get("/agents/{name}/changes")
def list_changes(
    name: str,
    _: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
    limit: Annotated[int, Query(ge=1, le=audit.CHANGES_CAP)] = 20,
) -> dict[str, object]:
    """CL-337: the last changes of ONE agent's project memberships and coordinator / operator
    flags (the audit trail CL-336 writes), newest first, at most `limit` (50). For a human admin
    (the owner included) only: an agent, the crewhub lead and the builder key are refused. Who,
    when and what; no key, no digest, no evidence beyond the project's slug."""
    if state.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
        raise ApiError("not_found", "agent not found", status=404)
    changes = audit.agent_changes(state.db, name, limit)
    names = NamesThen(state.db, {change["actorId"] for change in changes})
    for change in changes:
        if agent := names.at(change["actorId"], change["at"]):
            change["actorName"], change["actorNow"] = agent
    return {"changes": changes}


@router.get("/agents/{name}/keys")
def list_keys(
    name: str,
    _: Annotated[Principal, Depends(require_admin_or_lead)],
    service: AuthDep,
) -> dict[str, object]:
    """CL-235: the keys of ONE agent as bookkeeping only (fingerprint, scope, created, revoked, last
    use; never a digest): what `crewhub agent start` reads to prove a start (the key's last use). By
    design the crewhub lead sees the last use of ANY agent's keys here (it is bookkeeping, and the
    lead's team is every agent); no digest and no key ever leaves the server."""
    agent = service.keys.get_agent(name, with_keys=True)
    if agent is None:
        raise ApiError("not_found", "agent not found", status=404)
    keys = [
        AgentKeyOut(
            scope=k.scope,  # type: ignore[arg-type]  # `agent` | `admin` from the table
            fingerprint=k.fingerprint,
            created_at=k.created_at,
            revoked_at=k.revoked_at,
            last_used_at=k.last_used_at,
        )
        for k in agent.keys
    ]
    return {"keys": [k.model_dump(by_alias=True) for k in keys]}


class LaneUpsertRequest(Request):
    session: str
    pane: str
    kind: ProgramKind
    model: str
    effort: str | None = None
    cwd: str
    account_dir: str | None = None
    # CL-307: the claude account by NUMBER (1 = the standard account, whose folder is null).
    # Not together with `accountDir`; absent = as before.
    account_id: Annotated[int, Field(ge=1)] | None = None
    where: LanePlacement | None = None  # CL-286; absent keeps the stored one
    # CL-408: the lane revision the writer read; a lane that changed since (a close, an edit) is 409
    # `request_stale` and nothing is written. Absent = as before.
    revision: Annotated[int, Field(ge=1)] | None = None
    # CL-744: REFUSED here (a clear 422): a lane's program folder is set only through
    # `PUT /agents/{name}/lane/program-dir`; this write keeps the stored one
    program_dir: Annotated[str, Field(min_length=2, max_length=255)] | None = None


@router.delete("/agents/{name}")
def remove_agent(
    name: str,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> dict[str, object]:
    """CL-247: take an agent away (see `agents.remove_agent`): the owner (an admin) for any agent
    that is not protected, the crewhub lead (its admin key) only for a plain lead that is not
    itself. A 409 says why in a plain sentence; nothing is changed then."""
    return agent_service.remove_agent(state.db, state.bus, actor=principal, name=name)


@router.get("/agents/{name}/reads")
def reader_reads(
    name: str,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, object]:
    """CL-313: the latest requests of a READER agent's key (route template, member project, status;
    never a query, a ref or a body). A human admin only: a key of any agent is refused before this
    (a reader's table has no such route)."""
    if state.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
        raise ApiError("not_found", "agent not found")
    return {"reads": reader_log.list_reads(state.db, name, limit=limit)}  # empty: no reader key


@router.put("/agents/{name}/lane", dependencies=[Depends(session_needs_origin)])
def put_lane(
    name: str,
    body: LaneUpsertRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> dict[str, object]:
    """CL-235: what `crewhub agent start` writes after a proven start: the agent's lane (session,
    pane, kind, model, effort, account, cwd, lifecycle fixed), updated or created, audited
    `lanes.upsert`.
    The owner (an admin) for any agent; the crewhub lead only for a plain lead (see
    `agents.upsert_lane`). `resume_ids` is never touched."""
    return agent_service.upsert_lane(
        state.db,
        state.bus,
        actor=principal,
        name=name,
        session=body.session,
        pane=body.pane,
        kind=body.kind,
        model=body.model,
        effort=body.effort,
        cwd=body.cwd,
        account_dir=body.account_dir,
        where=body.where,
        account_id=body.account_id,
        expected_revision=body.revision,
        # CL-954: a browser that names no revision saw no lane
        expect_absent=body.revision is None and principal.via == "session",
        program_dir=body.program_dir,
    )


@router.put("/agents/{name}/lane/account", dependencies=[Depends(session_needs_origin)])
def put_lane_account(
    name: str,
    body: LaneAccountRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> dict[str, object]:
    """CL-330: change ONLY the claude account of a lead's or an operator's lane (see
    `agents.set_lane_account`): the owner and the other human admins, and an agent that carries the
    operator flag. CL-569: the OWNER may set the account of any claude lane (the postman's,
    a builder's). Any other principal (another team's key, the crewhub lead's included) gets
    403 `not_your_team` from the domain. Every other lane write is as it was
    (`PUT /agents/{name}/lane`)."""
    return agent_service.set_lane_account(
        state.db,
        state.bus,
        actor=principal,
        name=name,
        account_id=body.account_id,
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        must_name=principal.via == "session",
    )


@router.put("/agent-profiles/{profile_id}/model", dependencies=[Depends(session_needs_origin)])
def put_profile_model(
    profile_id: str,
    body: ProfileModelRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> dict[str, object]:
    """CL-605: change ONLY the model and the effort of a role profile (see
    `agents.set_profile_model`): a human admin only; every key, the crewhub lead's admin key
    included, gets 403 `not_your_team` from the domain. Used for NEW starts of the role (MODELS.md
    after the next export); no lane changes."""
    return agent_service.set_profile_model(
        state.db,
        state.bus,
        actor=principal,
        profile_id=profile_id,
        model=body.model,
        effort=body.effort,
        revision=body.revision,
        models=model_list.read_models(state.settings.config_dir),
    )


@router.put("/agents/{name}/lane/model", dependencies=[Depends(session_needs_origin)])
def put_lane_model(
    name: str,
    body: LaneModelRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> dict[str, object]:
    """CL-604: change ONLY the model and the effort of a claude lane (see `agents.set_lane_model`),
    with the same dependencies and principals as `PUT /agents/{name}/lane/account`: the owner and
    the other human admins, and an agent that carries the operator flag; the crewhub lead's key and
    every other principal get 403 `not_your_team`. Used from the lane's next start or restart."""
    return agent_service.set_lane_model(
        state.db,
        state.bus,
        actor=principal,
        name=name,
        model=body.model,
        effort=body.effort,
        # CL-665: the model list as `GET /api/models` reads it (the same function, the same folder)
        models=model_list.read_models(state.settings.config_dir),
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        must_name=principal.via == "session",
    )


def _operator_or_admin_or_lead(principal: PrincipalDep, request: HttpRequest) -> Principal:
    """An agent with the operator flag (the domain checks its row again), else the lane write's own
    principals (`require_admin_or_lead`: a human admin, the crewhub lead's admin key)."""
    if principal.kind == "agent" and principal.operator:
        return principal
    return require_admin_or_lead(principal, request)


@router.get("/agents/{name}/lane/program-dir")
def get_lane_program_dir(
    name: str,
    principal: Annotated[Principal, Depends(_operator_or_admin_or_lead)],
    state: StateDep,
) -> LaneProgramDirOut:
    """CL-744 (the coordinator, #1721): the program folder of ONE lane, for whoever may start that
    lane (see `agents.lane_program_dir_for_start`): a start of a lane it was not handed exports the
    SAVED folder. `GET /api/lanes` is unchanged (its folders stay a human admin's)."""
    return LaneProgramDirOut.model_validate(
        agent_service.lane_program_dir_for_start(state.db, actor=principal, name=name)
    )


@router.put("/agents/{name}/lane/program-dir", dependencies=[Depends(session_needs_origin)])
def put_lane_program_dir(
    name: str,
    body: LaneProgramDirRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> dict[str, object]:
    """CL-744: change ONLY the program's own folder of a codex or opencode lane (a codex home, an
    opencode settings folder, CL-770; null takes it
    away; see `agents.set_lane_program_dir`), with the same dependencies and principals as
    `PUT /agents/{name}/lane/model`: the owner and the other human admins, and an agent that
    carries the operator flag; the crewhub lead's key and every other principal get 403
    `not_your_team`. Used from the lane's next start or restart."""
    return agent_service.set_lane_program_dir(
        state.db,
        state.bus,
        actor=principal,
        name=name,
        program_dir=body.program_dir,
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        must_name=principal.via == "session",
    )


@router.put("/agents/{name}/lane/permission-mode")
def put_lane_permission_mode(
    name: str,
    body: LanePermissionModeRequest,
    principal: Annotated[Principal, Depends(require_owner_session)],
    state: StateDep,
) -> dict[str, object]:
    """CL-574: change ONLY the permission mode (`default` or `bypassPermissions`) of a claude lane
    (see `agents.set_lane_permission_mode`): the owner's own human session only (403 `owner_only`
    for anyone else, an agent key included). Used from the lane's next start or restart."""
    return agent_service.set_lane_permission_mode(
        state.db,
        state.bus,
        actor=principal,
        name=name,
        mode=body.permission_mode,
        owner_user_id=state.settings.owner_user_id,
        expected_revision=body.revision,
        must_name=principal.via == "session",
    )


@router.post("/agents/{name}/keys/{fingerprint}/revoke", status_code=204)
def revoke_key(
    name: str,
    fingerprint: str,
    principal: Annotated[Principal, Depends(require_admin)],
    service: AuthDep,
) -> Response:
    try:
        service.keys.revoke(name, fingerprint, actor_id=principal.id)
    except AgentKeyError:
        raise ApiError("not_found", "agent or key not found") from None
    return Response(status_code=204)


def _membership(
    name: str, slug: str, principal: Principal, service: AuthDep, state: StateDep, *, member: bool
) -> dict[str, object]:
    agent_service.set_membership(
        state.db,
        state.bus,
        name,
        slug,
        member=member,
        authorization=principal,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
    with_keys = _read_sensitive(principal)
    agent = service.keys.get_agent(name, with_keys=with_keys)
    assert agent is not None
    extras = agent_service.agent_extras(state.db, with_rights=with_keys)[name]
    return _managed_response(
        AgentDetailResponse(
            agent=agent_detail_out(
                agent,
                extras,
                with_keys=with_keys,
            )
        ).dump(),
        state,
    )


@router.put("/agents/{name}/projects/{slug}")
def add_membership(
    name: str,
    slug: str,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    service: AuthDep,
    state: StateDep,
) -> dict[str, object]:
    """Admin: the agent becomes a member of the project. Asking twice changes nothing. Audited."""
    return _membership(name, slug, principal, service, state, member=True)


@router.delete("/agents/{name}/projects/{slug}")
def remove_membership(
    name: str,
    slug: str,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    service: AuthDep,
    state: StateDep,
) -> dict[str, object]:
    """Admin: the membership ends. "Lead of" is the project's own setting and is not touched.
    It works in an archived project too."""
    return _membership(name, slug, principal, service, state, member=False)


def _answer_delegation(
    ident: str, principal: PrincipalDep, state: StateDep, *, decline: bool
) -> dict[str, object]:
    """The owner's click on a delegated request that came back `confirmation_required`: the
    delegation is confirmed (or declined) here and consumed when the lead retries the exact
    request. Nothing else hangs on it since the action road is gone (CL-233)."""
    with write_tx(state.db, state.bus) as tx:
        require_owner_ready(tx, state.settings.owner_user_id)
        row = delegations.confirm(
            tx, ident, principal, state.settings.owner_user_id, decline=decline
        )
        audit.record(
            tx,
            actor_id=principal.id,
            action="delegation.decline" if decline else "delegation.confirm",
            target_id=row["target_id"],
            outcome="declined" if decline else "confirmed",
            evidence={
                "messageId": row["message_id"],
                "author": row["user_id"],
                "payloadHash": row["payload_hash"],
                "revision": row["expected_revision"],
            },
        )
        return {
            "delegation": {
                "id": row["id"],
                "action": row["action"],
                "targetId": row["target_id"],
                "payloadHash": row["payload_hash"],
                "expectedRevision": row["expected_revision"],
                "expiresAt": row["expires_at"],
                "confirmedAt": row["confirmed_at"],
                "declinedAt": row["declined_at"],
            }
        }


@router.get("/delegations/pending")
def pending_delegations(principal: PrincipalDep, state: StateDep) -> PendingRequestsResponse:
    """The owner's bound requests that wait for a click (CL-240): the cards of the chat."""
    owner = state.settings.owner_user_id
    require_owner_ready(state.db, owner)
    require_owner(state.db, principal.id, owner)
    return PendingRequestsResponse(
        requests=[
            PendingRequestOut.model_validate(row)
            for row in delegations.pending_for_owner(state.db, owner)
        ],
        confirmed=[
            ConfirmedRequestOut.model_validate(row)
            for row in delegations.confirmed_for_owner(state.db, owner)
        ],
    )


@router.post("/delegations/{ident}/confirm")
def confirm_delegation(ident: str, principal: PrincipalDep, state: StateDep) -> dict[str, object]:
    return _answer_delegation(ident, principal, state, decline=False)


@router.post("/delegations/{ident}/decline")
def decline_delegation(ident: str, principal: PrincipalDep, state: StateDep) -> dict[str, object]:
    return _answer_delegation(ident, principal, state, decline=True)


@router.post("/delegations/{ident}/withdraw")
def withdraw_delegation(ident: str, principal: PrincipalDep, state: StateDep) -> WithdrawnResponse:
    """The owner takes a confirmed request back that nobody has used yet. The answer says what is
    so now; a second click says the same."""
    outcome = delegations.withdraw_request(
        state.db, state.bus, ident, principal, state.settings.owner_user_id
    )
    return WithdrawnResponse.model_validate({"outcome": outcome})
