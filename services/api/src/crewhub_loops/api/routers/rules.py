"""CL-115: the review and process rules of a project, and the overrides of one ticket.

Anyone signed in reads them (agents follow the effective rules). Writing is for people only: a
project's rules by an admin, a ticket's overrides by a person at creation (`POST /api/tickets`)
and by an admin afterwards. The PUT routes need a human admin (`require_admin`) and the domain
checks it again in the write transaction, after the freeze check: a caller that skips the route
fails."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from pydantic import JsonValue
from starlette.concurrency import run_in_threadpool

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_admin, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.rules import (
    PutRulesRequest,
    PutTicketRulesRequest,
    RuleOut,
    RulesResponse,
    TicketRuleOut,
    TicketRulesResponse,
)
from crewhub_loops.domain import projects as project_service
from crewhub_loops.domain import rules as rule_service
from crewhub_loops.domain import tickets as ticket_service

MOUNT_ORDER = 270  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "rules.override": {"after", "before", "changed", "revision"},
    # CL-115: a project rule changed (one row per rule), a ticket's overrides set or cleared
    "rules.set": {"after", "before", "key", "revision"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "builder_read": [
        # the rules to follow (CL-115): the project's values, and the ticket's overrides
        # on top
        ("GET", "/api/projects/{slug}/rules", "project-slug"),
        ("GET", "/api/tickets/{ref}/rules", "ticket"),
    ],
    "viewer_read": [
        ("GET", "/api/tickets/{ref}/rules"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])

MAX_RULES_BODY_BYTES = 8 * 1024


def _json(value: object) -> JsonValue:
    return cast(JsonValue, value)


def _rule_out(s: rule_service.RuleState) -> RuleOut:
    r = s.rule
    return RuleOut(
        key=r.key,
        group=r.group,
        label=r.label,
        type=r.type,
        options=list(r.options) if r.type in ("enum", "set") else None,
        minimum=r.minimum if r.type == "int" else None,
        maximum=r.maximum if r.type == "int" else None,
        default=_json(r.default),
        value=_json(s.value),
        revision=s.revision,
        updated_at=s.updated_at,
        updated_by=s.updated_by,
    )


def rules_out(state: StateDep, slug: str) -> RulesResponse:
    project = project_service.get_project(state.db, slug)
    return RulesResponse(
        rules=[_rule_out(s) for s in rule_service.list_rules(state.db, str(project["id"]))]
    )


def ticket_rules_out(state: StateDep, ref: str) -> TicketRulesResponse:
    ticket = ticket_service.get_ticket(state.db, ref)
    eff = rule_service.effective_rules(state.db, ticket)
    project = project_service.get_project_by_id(state.db, str(ticket["project_id"]))
    return TicketRulesResponse(
        ticket=ticket["key"],
        project=project["slug"],
        effective={k: _json(v) for k, v in eff.values.items()},
        rules=[
            TicketRuleOut(
                key=e.rule.key,
                group=e.rule.group,
                label=e.rule.label,
                value=_json(e.value),
                source=e.source,
                project_value=_json(e.project_value),
                ticket_value=_json(e.ticket_value),
            )
            for e in eff.rules
        ],
        overridden=bool(eff.overrides),
        overrides={k: _json(v) for k, v in eff.overrides.items()},
        overridden_by=eff.overridden_by,
        overridden_at=eff.overridden_at,
        revision=eff.revision,
        rules_hash=eff.hash,
    )


@router.get("/projects/{slug}/rules")
def get_rules(slug: str, state: StateDep) -> RulesResponse:
    """The project's own values (`revision` 0 = never set: the default applies)."""
    return rules_out(state, slug)


@router.put("/projects/{slug}/rules")
async def put_rules(
    slug: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> RulesResponse:
    """Admin, a person: a batch of changes, all or nothing, each a compare-and-swap (409)."""
    body = await parse_capped(request, PutRulesRequest, MAX_RULES_BODY_BYTES)
    await run_in_threadpool(
        rule_service.set_rules,
        state.db,
        state.bus,
        slug,
        [rule_service.RuleChange(c.key, c.value, c.revision) for c in body.changes],
        actor_id=principal.id,
    )
    return rules_out(state, slug)


@router.get("/tickets/{ref}/rules")
def get_ticket_rules(ref: str, state: StateDep) -> TicketRulesResponse:
    """The rules to follow for this ticket: the project's values plus the ticket's overrides."""
    return ticket_rules_out(state, ref)


@router.put("/tickets/{ref}/rules")
async def put_ticket_rules(
    ref: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> TicketRulesResponse:
    """Admin, a person: replace the overrides (empty clears), compare-and-swap on `revision`."""
    body = await parse_capped(request, PutTicketRulesRequest, MAX_RULES_BODY_BYTES)
    await run_in_threadpool(
        rule_service.set_ticket_overrides,
        state.db,
        state.bus,
        ref,
        body.overrides,
        revision=body.revision,
        actor_id=principal.id,
    )
    return ticket_rules_out(state, ref)
