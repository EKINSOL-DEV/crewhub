"""Agents Management, the inventory (CL-41 AG2, PLAN-crewhub-loops-agents §5.2): lanes, profiles,
policy overrides, Claude accounts, and the flags of the installation.

The four reads are the admins' (CL-70): a human admin sees everything; the crewhub lead's admin key
sees the same rows without what names the host (an account's directory, a lane's cwd, env and resume
ids), because it needs a lane's revision to ask for an action; nobody else reads them. The flags
themselves are readable by every signed-in principal and written by the owner only.
"""

import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import (
    Principal,
    require_admin,
    require_owner_session,
    require_user,
)
from crewhub_loops.contracts.agents import (
    AgentLane,
    AgentProfileOut,
    AgentProfilesResponse,
    ClaudeAccountCheckOut,
    ClaudeAccountOut,
    ClaudeAccountResponse,
    ClaudeAccountsResponse,
    GlobalFeatureResponse,
    LaneDesired,
    LaneObserved,
    LaneOut,
    LanesResponse,
    PolicyOverrideOut,
    PolicyOverridesResponse,
    PutClaudeAccountRequest,
    PutGlobalFeatureRequest,
)
from crewhub_loops.contracts.common import Request as ContractRequest
from crewhub_loops.contracts.projects import FeatureOut
from crewhub_loops.domain import account_checks, agent_validation
from crewhub_loops.domain import agents as agent_service
from crewhub_loops.domain import features as feature_service
from crewhub_loops.domain.boundary_list import Shown
from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import now_iso

MOUNT_ORDER = 230  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "claude-account.update": {"after", "before", "changed"},
    # the last two: the owner turned the project roles on without a whole day on Log, and why
    "feature.global.set": {"revision", "value", "withoutWholeDay", "reason", "firstStart"},
    # CL-68: an override that the import made active ends when the owner switches the flag off
    "inventory.rule_deactivated": {"overrideId", "reason", "role", "why"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("PUT", "/api/claude-accounts/{account_id}/check"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "gate_sync_read": [
        ("GET", "/api/features/global/{key}", ("gate_slots", "light_slots")),
    ],
}
router = APIRouter(prefix="/api")

MAX_BODY_BYTES = 8 * 1024


def _lane_fields(lane: agent_service.LaneView) -> dict[str, Any]:
    row = lane.row
    return {
        "id": row["id"],
        "kind": row["kind"],
        "session": row["session"],
        "name": row["name"],
        "pane": row["pane"],
        "desired": LaneDesired(
            model=row["desired_model"],
            effort=row["desired_effort"],
            account=row["desired_account"],
            permission_mode=row["permission_mode"],
        ),
        "observed": (
            LaneObserved(
                kind=row["o_kind"],
                model=row["o_model"],
                effort=row["o_effort"],
                account=row["o_account"],
                permission_mode=row["o_permission_mode"],
                source=row["o_source"],
            )
            if lane.observed
            else None
        ),
        "observed_at": row["o_seen_at"],
        "drift": lane.drift,
        "lifecycle": row["lifecycle"],
        "restarting": lane.restarting,
    }


def agent_lane(lane: agent_service.LaneView) -> AgentLane:
    """The lane as `GET /api/agents` shows it."""
    return AgentLane(**_lane_fields(lane))


def lane_out(lane: agent_service.LaneView, *, admin: bool) -> LaneOut:
    """The lane of the inventory. Where it runs, what it resumes and its env are for admins."""
    row = lane.row
    return LaneOut(
        **_lane_fields(lane),
        agent_id=row["agent_id"],
        workspace=row["workspace"],
        anchor_pane=row["anchor_pane"],
        split_direction=row["split_direction"],
        where=row["placement"],
        profile_id=row["profile_id"],
        cwd=row["cwd"] if admin else None,
        program_dir=row["desired_program_dir"] if admin else None,  # CL-744: a host fact
        resume_ids=agent_service.json_object(row["resume_ids"]) if admin else None,
        env=(
            {
                key: value
                for key, value in agent_service.json_object(row["env"]).items()
                if key in agent_validation.ENV_KEYS
                and re.search(r"token|key|secret|password", key, re.IGNORECASE) is None
                and not agent_validation.key_like(value)
            }
            if admin
            else None
        ),
        closed_at=row["closed_at"],
        closed_note=row["closed_note"],
        sort=row["sort"],
        revision=row["revision"],
    )


def _feature_out(state: feature_service.FeatureState) -> FeatureOut:
    return FeatureOut(
        key=state.feature.key,
        label=state.feature.label,
        type=state.feature.type,
        value=state.value,
        default=state.feature.default,
        options=list(state.feature.options) or None,
        minimum=state.feature.minimum if state.feature.type == "int" else None,
        maximum=state.feature.maximum if state.feature.type == "int" else None,
        revision=state.revision,
        updated_at=state.updated_at,
        updated_by=state.updated_by,
    )


def _global_feature(
    state: feature_service.FeatureState, principal: Principal, reader: Reader
) -> GlobalFeatureResponse:
    held = None
    if principal.is_admin and state.feature.key == feature_service.AGENT_WRITE_BOUNDARY:
        held = feature_service.write_boundary_held(reader)
    return GlobalFeatureResponse(feature=_feature_out(state), held=held)


def _account_out(
    row: Any, *, admin: bool, checks: dict[int, dict[str, Any]] | None = None
) -> ClaudeAccountOut:
    """The directory of an account is shown to an admin only (it names a path of the host)."""
    found = (checks or {}).get(int(row["id"]))
    return ClaudeAccountOut(
        id=row["id"],
        label=row["label"],
        config_dir=row["config_dir"] if admin else None,
        resets=row["resets"],
        check=None
        if found is None
        else ClaudeAccountCheckOut(
            state=found["state"],
            checked_at=found["checkedAt"],
            same_as=found["sameAs"],
        ),
    )


@router.get("/lanes")
def get_lanes(
    principal: Annotated[Principal, Depends(require_admin_or_lead)], state: StateDep
) -> LanesResponse:
    """Every lane of the inventory, closed ones and lanes without an agent too."""
    return LanesResponse(
        lanes=[lane_out(v, admin=principal.is_admin) for v in agent_service.list_lanes(state.db)]
    )


@router.get("/agent-profiles", dependencies=[Depends(require_admin_or_lead)])
def get_profiles(state: StateDep) -> AgentProfilesResponse:
    counts = agent_service.profile_lane_counts(state.db)
    return AgentProfilesResponse(
        profiles=[
            AgentProfileOut(
                lanes=counts.get(str(r["id"]), 0),
                id=r["id"],
                key=r["key"],
                variant=r["variant"],
                label=r["label"],
                kind=r["kind"],
                model=r["model"],
                effort=r["effort"],
                members_text=r["members_text"],
                sort=r["sort"],
                revision=r["revision"],
            )
            for r in agent_service.list_profiles(state.db)
        ]
    )


@router.get("/policy-overrides", dependencies=[Depends(require_admin_or_lead)])
def get_overrides(state: StateDep) -> PolicyOverridesResponse:
    """Every override, ended ones too; `live` says which govern now."""
    now = now_iso()
    return PolicyOverridesResponse(
        overrides=[
            PolicyOverrideOut(
                id=r["id"],
                scope=r["scope"],
                scope_ref=r["scope_ref"],
                model=r["model"],
                effort=r["effort"],
                account_id=r["account_id"],
                reason=r["reason"],
                until=r["until"],
                ends_on_quota=bool(r["ends_on_quota"]),
                ticket_id=r["ticket_id"],
                set_by=r["set_by"],
                created_at=r["created_at"],
                ended_at=r["ended_at"],
                live=agent_service.override_live(r, now),
            )
            for r in agent_service.list_overrides(state.db)
        ]
    )


@router.get("/claude-accounts")
def get_accounts(
    principal: Annotated[Principal, Depends(require_admin_or_lead)], state: StateDep
) -> ClaudeAccountsResponse:
    checks = account_checks.checks(state.db)
    return ClaudeAccountsResponse(
        accounts=[
            _account_out(r, admin=principal.is_admin, checks=checks)
            for r in agent_service.list_accounts(state.db)
        ]
    )


class ClaudeAccountCheckRequest(ContractRequest):
    """CL-330: what `crewhub accounts check` found for one account folder (fixed fields only)."""

    state: Literal["signed_in", "signed_out", "folder_missing", "unknown"]
    org_key: str | None = None


@router.put("/claude-accounts/{account_id}/check")
def put_account_check(
    account_id: int,
    body: ClaudeAccountCheckRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> dict[str, object]:
    """CL-330: record the latest check of one account folder. Who: the SAME right as reading the
    account inventory (`GET /claude-accounts`): a human admin, or the crewhub lead's admin key. The
    only identity is a 12-hex fingerprint of the organisation's id: no id, no name, no token, no
    e-mail."""
    return account_checks.record_check(
        state.db,
        state.bus,
        actor=principal,
        account_id=account_id,
        state=body.state,
        org_key=body.org_key,
    )


@router.put("/claude-accounts/{account_id}")
async def put_account(
    account_id: int,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> ClaudeAccountResponse:
    """The owner: the label and the directory of an account. 409 `authority_files` until the
    cutover (MODELS.md is the source of the accounts until then)."""
    body = await parse_capped(request, PutClaudeAccountRequest, MAX_BODY_BYTES)
    row = await state.db.workers.run_in_threadpool(
        agent_service.update_account,
        state.db,
        state.bus,
        account_id,
        label=body.label,
        config_dir=body.config_dir,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
    return ClaudeAccountResponse(account=_account_out(row, admin=True))


@router.get("/features/global/{key}")
def get_global_feature(
    key: str, principal: Annotated[Principal, Depends(require_user)], state: StateDep
) -> GlobalFeatureResponse:
    """A flag of the installation, as it is stored."""
    stored = feature_service.get_global_feature(state.db, key)
    return _global_feature(stored, principal, state.db)


@router.put("/features/global/{key}")
async def put_global_feature(
    key: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> GlobalFeatureResponse:
    """The owner sets a flag. Compare-and-swap on `revision` (409 `version_conflict`)."""
    body = await parse_capped(request, PutGlobalFeatureRequest, MAX_BODY_BYTES)
    if key == feature_service.AGENT_WRITE_BOUNDARY and body.value == "on":
        require_owner_session(request, principal)  # CL-315: from the page with the list only
    feature = await state.db.workers.run_in_threadpool(
        feature_service.set_global_feature,
        state.db,
        state.bus,
        key,
        body.value,
        revision=body.revision,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        shown=None if body.list is None else Shown(body.list.since, body.list.mark),
    )
    return _global_feature(feature, principal, state.db)
