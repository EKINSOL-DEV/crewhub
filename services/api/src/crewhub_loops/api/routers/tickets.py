"""Tickets, history and the shared list filter (PLAN §2)."""

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query, Request, Response
from pydantic import AwareDatetime

from crewhub_loops.api.bodies import sanitize_input
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.link_input import resolve_links
from crewhub_loops.api.serializers import Lookup, TicketBatch, ticket_detail
from crewhub_loops.api.shows_outside import ShowsOutside, refuse_unmarked, written
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.builder import builder_view
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_agent_role,
    require_human,
    require_user,
)
from crewhub_loops.auth.write_boundary import judged_in_route, note_create, write_boundary
from crewhub_loops.contracts.common import Kind, Priority, Status
from crewhub_loops.contracts.links import AddLinkRequest, LinkResponse
from crewhub_loops.contracts.progress import (
    ProgressCreated,
    ProgressItem,
    ProgressRequest,
    ProgressResponse,
)
from crewhub_loops.contracts.tickets import (
    CreateTicketRequest,
    HistoryItem,
    HistoryResponse,
    MovedTicket,
    MoveTicketRequest,
    MoveTicketResponse,
    ParkRequest,
    PatchTicketRequest,
    ReadyForDeployRequest,
    TicketLookupItem,
    TicketLookupResponse,
    TicketResponse,
    TicketsResponse,
    TickRequest,
)
from crewhub_loops.domain import board as board_service
from crewhub_loops.domain import checklists as checklist_service
from crewhub_loops.domain import history as history_service
from crewhub_loops.domain import (
    lifecycle,
    outside,
    plugin_status,
    scheduled_tasks,
    table_sort,
    typed_text,
    waits,
)
from crewhub_loops.domain import park as park_service
from crewhub_loops.domain import progress as progress_service
from crewhub_loops.domain import ready_for_deploy as ready_service
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.domain.board import KEEP_WAIT
from crewhub_loops.domain.history_names import NamesThen
from crewhub_loops.domain.links import add_link_tx
from crewhub_loops.domain.move_resolution import KEEP_RESOLUTION
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.tickets import TicketFilter, TicketHook
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.watchdog_read import StateFilter
from crewhub_loops.ids import MILESTONE_ID_RE
from crewhub_loops.links.service import get_service
from crewhub_loops.uploads import RemovedFiles, attachment_hook, bind

MOUNT_ORDER = 300  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-159: a ticket parked until a time (the reason is the ticket history's: the audit keeps its
    # length), the assignee's own park refused, a park cleared
    "ticket.park": {"reason", "reasonLength", "until"},
    "ticket.unpark": {"until"},
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "builder_read": [
        # `?project=<slug>` is required, exactly once, and must be a member project
        ("GET", "/api/tickets", "project-query"),
        ("GET", "/api/tickets/{ref}", "ticket"),
        ("GET", "/api/tickets/{ref}/history", "ticket"),
        # CL-319: the ticket's own previous descriptions (the same text its read already
        # shows)
        ("GET", "/api/tickets/{ref}/body-revisions", "ticket"),
        ("GET", "/api/tickets/{ref}/body-revisions/{revision_id}", "ticket"),
    ],
    "viewer_read": [
        ("GET", "/api/tickets"),
        ("GET", "/api/tickets/lookup"),
        ("GET", "/api/tickets/{ref}"),
        ("GET", "/api/tickets/{ref}/body-revisions"),
        ("GET", "/api/tickets/{ref}/body-revisions/{revision_id}"),
        ("GET", "/api/tickets/{ref}/history"),
        ("GET", "/api/tickets/{ref}/progress"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])


def list_filter(
    app: StateDep,
    principal: PrincipalDep,
    status: Annotated[list[Status] | None, Query()] = None,
    assignee: Annotated[list[str] | None, Query()] = None,
    label: Annotated[list[str] | None, Query()] = None,
    priority: Annotated[list[Priority] | None, Query()] = None,
    kind: Annotated[list[Kind] | None, Query()] = None,
    waiting_on: Annotated[str | None, Query(alias="waitingOn")] = None,
    state: Annotated[list[StateFilter] | None, Query()] = None,
    milestone: Annotated[list[str] | None, Query()] = None,
    subtasks: Annotated[Literal["hide", "include", "only"], Query()] = "hide",
    resolution: Annotated[list[Literal["rejected", "none"]] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    closed_since: Annotated[AwareDatetime | None, Query(alias="closedSince")] = None,
    updated_since: Annotated[AwareDatetime | None, Query(alias="updatedSince")] = None,
    words: Annotated[list[str] | None, Query(alias="pluginStatus", max_length=20)] = None,
) -> TicketFilter:
    """The `GET /api/tickets` and `GET /api/board/{slug}` filters; `me` is the caller."""

    def me(handle: str) -> str:
        return principal.id if handle == "me" else handle

    for ref in milestone or []:  # `ms_…` ids and `none`
        if ref != "none" and not MILESTONE_ID_RE.match(ref):
            raise ApiError("validation_error", "Unknown milestone", {"field": "milestone"})

    return TicketFilter(
        status=list(status or []),
        assignee=[me(h) for h in assignee or []],
        label=list(label or []),
        priority=list(priority or []),
        kind=list(kind or []),
        waiting_on=None if waiting_on is None else me(waiting_on),
        state=list(state or []),
        milestone=list(dict.fromkeys(milestone or [])),
        subtasks=subtasks,
        resolution=list(dict.fromkeys(resolution or [])),
        q=q or None,
        closed_since=closed_since,
        updated_since=updated_since,
        plugin_status=plugin_status.filter_clause(app.db, words) if words else None,
    )


FilterDep = Annotated[TicketFilter, Depends(list_filter)]


@router.get("/tickets", response_model=TicketsResponse)
def list_tickets(
    state: StateDep,
    principal: PrincipalDep,
    flt: FilterDep,
    project: str | None = None,
    parent: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    sort: Annotated[
        Literal["priority", "key", "title", "status", "assignee", "updated"] | None, Query()
    ] = None,
    direction: Annotated[table_sort.SortDir, Query(alias="dir")] = "asc",
) -> Any:
    if project is not None:
        flt.project_id = str(get_project(state.db, project)["id"])
    if parent is not None:  # the subtasks of one ticket (a key or an id)
        flt.parent_id = str(ticket_service.get_ticket(state.db, parent)["id"])
    rows, next_cursor = ticket_service.list_tickets(
        state.db, flt, limit=limit, cursor=cursor, sort=table_sort.make_sort(sort, direction)
    )
    response = TicketsResponse(
        tickets=TicketBatch(
            state.db, rows, person_id=principal.id if principal.is_human else None
        ).summaries(),
        next_cursor=next_cursor,
    )
    if principal.builder_reader or principal.reader:
        return builder_view(state.db, principal.id, response)
    return response


@router.post("/tickets", status_code=201)
@judged_in_route
def create_ticket(
    body: CreateTicketRequest,
    principal: PrincipalDep,
    state: StateDep,
    request: Request,
    background: BackgroundTasks,
) -> TicketResponse:
    if body.rule_overrides is not None and not principal.is_human:
        # CL-115: only a person overrides the rules; refused before anything is read or written
        raise ApiError(
            "overrides_people_only", "Only a person can override the rules of a ticket", status=403
        )
    note_create(
        state, request, principal, body.project
    )  # CL-315: judged from the parsed model (recorded; refused in `on`)
    svc = get_service(state)
    targets = resolve_links(svc, body.links)
    link_ids: list[str] = []

    def add_links(tx: Tx, ticket: sqlite3.Row) -> None:
        for found in targets:
            if found.type == "ticket" and found.ref == ticket["key"]:
                continue  # a ticket never links to itself
            link = add_link_tx(
                tx,
                ticket,
                actor_id=principal.id,
                type_=found.type,
                link_ref=found.ref,
                url=found.url,
            )
            link_ids.append(str(link["id"]))

    # the ticket does not exist yet: the hook accepts the caller's own drafts only
    sanitized = sanitize_input(body, hook=attachment_hook(state.db, principal.id, None))
    attachment_ids = [
        *(() if sanitized is None else sanitized.attachment_ids),
        *body.attachment_ids,
    ]

    def add_links_and_attachments(tx: Tx, ticket: sqlite3.Row) -> None:
        add_links(tx, ticket)
        bind(tx, str(ticket["id"]), None, attachment_ids, principal)
        if body.run is not None:  # CL-497 S5: counted in this transaction, or nothing is made
            scheduled_tasks.account_output(
                tx, principal, body.run, "ticket", str(ticket["project_id"]), str(ticket["id"])
            )

    kwargs: dict[str, Any] = {}
    for name in ("kind", "priority", "status"):
        if getattr(body, name) is not None:
            kwargs[name] = getattr(body, name)
    typed = typed_text.plain("title", body.title)
    if sanitized is not None:
        typed += typed_text.rich("description", sanitized.doc, sanitized.body_text)
    row = ticket_service.create_ticket(
        state.db,
        state.bus,
        actor_id=principal.id,
        project=body.project,
        title=body.title,
        check_typed=typed_text.check_typed(typed),
        body=None if sanitized is None else sanitized.envelope,
        body_text="" if sanitized is None else sanitized.body_text,
        assignee_id=body.assignee_id,
        waiting_on_id=body.waiting_on_id,
        label_ids=body.labels,
        deploy_unavailable=lifecycle.unavailable(state.services, "deploy"),
        extra=add_links_and_attachments,
        milestone_id=body.milestone_id,
        held=body.held,
        parent=body.parent,
        rule_overrides=body.rule_overrides,
        template=body.template,
        **kwargs,
    )
    for link_id in link_ids:  # after the commit; never raises
        background.add_task(svc.fetch_in_background, link_id)
    return TicketResponse(ticket=ticket_detail(state.db, row, principal))


@router.get("/tickets/lookup")
def lookup_tickets(
    keys: Annotated[str, Query(max_length=ticket_service.LOOKUP_QUERY_MAX)], state: StateDep
) -> TicketLookupResponse:
    """CL-114: the title and state behind the ticket keys of a text (a comma list; the first 50
    distinct valid keys are answered, the rest left out), for the link and its card. Not the
    ticket: no body, no comments, no people, no refresh in the background. A key that does not
    exist or that the caller may not read is absent."""
    rows = ticket_service.lookup_keys(state.db, [k.strip() for k in keys.split(",") if k.strip()])
    marked = outside.tickets(state.db, (r["id"] for r in rows))
    return TicketLookupResponse(
        tickets=[
            TicketLookupItem(
                key=r["key"],
                title=r["title"],
                status=r["status"],
                resolution=r["resolution"],
                priority=r["priority"],
                archived=r["archived_at"] is not None,
                from_outside=r["id"] in marked,
            )
            for r in rows
        ]
    )


@router.get("/tickets/{ref}", response_model=TicketResponse)
def get_ticket(
    ref: str,
    state: StateDep,
    background: BackgroundTasks,
    principal: PrincipalDep,
    shows: ShowsOutside,
) -> Any:
    row = ticket_service.get_ticket(state.db, ref)
    response = TicketResponse(ticket=ticket_detail(state.db, row, principal))
    refuse_unmarked(shows, response.ticket.from_outside)
    if principal.builder_reader or principal.reader:
        # the read-only builder key and a reader key cause no write at all (no link-cache refresh:
        # it fetches out and writes) and see other projects' tickets as keys only (CL-120, CL-313)
        return builder_view(state.db, principal.id, response)
    if principal.viewer:
        # L1: a viewer key causes no write at all either; it reads the whole installation, so there
        # is nothing to redact
        return response
    background.add_task(get_service(state).refresh_stale_in_background, str(row["id"]))
    return response


@router.post("/tickets/{ref}/links", status_code=201)
def add_ticket_link(
    ref: str,
    body: AddLinkRequest,
    principal: PrincipalDep,
    state: StateDep,
    background: BackgroundTasks,
) -> LinkResponse:
    """`{text}` or `{type, ref}`: 400 `no_link_type`, 409 when the ticket already has the link."""
    svc = get_service(state)
    found = svc.resolve(body)
    ticket = ticket_service.get_ticket(state.db, ref)
    if found.type == "ticket" and found.ref == ticket["key"]:
        raise ApiError("validation_error", "A ticket cannot link to itself")
    link = svc.add(ref, principal.id, body)
    background.add_task(svc.fetch_in_background, link.id)
    return LinkResponse(link=link)


@router.delete("/tickets/{ref}/links/{link_id}", status_code=204)
def remove_ticket_link(
    ref: str, link_id: str, principal: PrincipalDep, state: StateDep
) -> Response:
    get_service(state).remove(ref, link_id, principal.id)
    return Response(status_code=204)


@router.patch("/tickets/{ref}")
def patch_ticket(
    state: StateDep,
    ref: str,
    body: PatchTicketRequest,
    principal: PrincipalDep,
    request: Request,
) -> TicketResponse:
    given = body.model_fields_set
    changes: dict[str, Any] = {}
    for name in ("title", "kind", "priority", "labels"):
        if name in given and getattr(body, name) is not None:
            changes[name] = getattr(body, name)
    for name in ("assignee_id", "waiting_on_id", "milestone_id"):
        if name in given:  # an explicit null clears the value
            changes[name] = getattr(body, name)
    if "held" in given and body.held is not None:  # `false` releases a prepared ticket
        changes["held"] = body.held
    extra: TicketHook | None = None
    removed = RemovedFiles()
    typed = typed_text.plain("title", changes.get("title"))  # only what is SENT is judged
    if "body" in given or "body_markdown" in given:
        ticket_id = str(ticket_service.get_ticket(state.db, ref)["id"])
        hook = attachment_hook(state.db, principal.id, ticket_id, removed)
        sanitized = sanitize_input(body, hook=hook)
        if sanitized is not None:
            new_ids = removed.without(sanitized.attachment_ids)

            def bind_attachments(tx: Tx, ticket: sqlite3.Row) -> None:
                bind(tx, str(ticket["id"]), None, new_ids, principal)

            extra = bind_attachments
            changes["body"] = sanitized.envelope
            changes["body_text"] = sanitized.body_text
            typed += typed_text.rich("description", sanitized.doc, sanitized.body_text)
        else:  # an explicit null (and nothing else) clears the body
            changes["body"] = None
            changes["body_text"] = ""
    row = ticket_service.update_ticket(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        version=body.version,
        changes=changes,
        deploy_unavailable=lifecycle.unavailable(state.services, "deploy"),
        before=removed.check,
        extra=extra,
        check_typed=typed_text.check_typed(typed),
    )
    return written(state, row, request, principal)


@router.post("/tickets/{ref}/withdraw")
def withdraw_wait(
    state: StateDep, ref: str, principal: PrincipalDep, request: Request
) -> TicketResponse:
    """Take a question back (CL-134): the ticket waits on nobody. Only the one who asked, the
    project lead, an operator, an admin or the person asked (`domain/waits.py`)."""
    with write_tx(state.db, state.bus) as tx:
        row = waits.withdraw(tx, ref, principal.id)
    return written(state, row, request, principal)


@router.post("/tickets/{ref}/move")
def move_ticket(
    state: StateDep,
    ref: str,
    body: MoveTicketRequest,
    principal: PrincipalDep,
) -> MoveTicketResponse:
    row = board_service.move_ticket(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        version=body.version,
        status=body.status,
        after_id=body.after_id,
        # `resolution` left out keeps it on a reorder; an explicit null makes a plain Done
        resolution=body.resolution if "resolution" in body.model_fields_set else KEEP_RESOLUTION,
        reason=body.reason,
        waiting_on_id=body.waiting_on_id if "waiting_on_id" in body.model_fields_set else KEEP_WAIT,
        word=body.plugin_status if "plugin_status" in body.model_fields_set else plugin_status.KEEP,
    )
    return MoveTicketResponse(
        ticket=MovedTicket(
            id=row["id"],
            status=row["status"],
            plugin_status=plugin_status.by_ticket(state.db, [row["id"]]).get(row["id"]),
            resolution=row["resolution"],
            resolution_reason=row["resolution_reason"],
            position=row["position"],
            version=row["version"],
        )
    )


@router.post("/tickets/{ref}/ready-for-deploy")
def ready_for_deploy(
    state: StateDep,
    ref: str,
    body: ReadyForDeployRequest,
    principal: PrincipalDep,
    request: Request,
) -> TicketResponse:
    """CL-128: mark or unmark an In progress ticket for the next deploy (a person, or the project's
    lead)."""
    row = ready_service.set_ready(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        version=body.version,
        ready=body.ready,
        deploy_unavailable=lifecycle.unavailable(state.services, "deploy"),
    )
    return written(state, row, request, principal)


@router.put("/tickets/{ref}/park")
def park_ticket(
    state: StateDep, ref: str, body: ParkRequest, principal: PrincipalDep, request: Request
) -> TicketResponse:
    """CL-159: park a Planned or In progress ticket (CL-766) until a time, with a reason: the
    watchdog's notices about it are silent until then. A person or a lead agent that is not the
    ticket's assignee (never the assignee alone)."""
    row = park_service.park(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        version=body.version,
        until=body.until,
        reason=body.reason,
    )
    return written(state, row, request, principal)


@router.delete("/tickets/{ref}/park")
def unpark_ticket(
    state: StateDep,
    ref: str,
    version: Annotated[int, Query()],
    principal: PrincipalDep,
    request: Request,
) -> TicketResponse:
    """CL-159: clear the park. The same people, and the assignee too."""
    row = park_service.unpark(state.db, state.bus, ref, actor_id=principal.id, version=version)
    return written(state, row, request, principal)


@router.put("/tickets/{ref}/checklists/{checklist_id}/items/{item_id}")
def tick_checklist_item(
    state: StateDep,
    ref: str,
    checklist_id: str,
    item_id: str,
    body: TickRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> TicketResponse:
    """CL-373 b: tick or untick one line of a list an automation put on the ticket. A PERSON only
    (an agent key is refused before anything is read: it reads the list, it does not tick it).
    Setting the state a line already has changes nothing."""
    row = checklist_service.tick(
        state.db, state.bus, ref, checklist_id, item_id, actor_id=principal.id, done=body.done
    )
    return TicketResponse(ticket=ticket_detail(state.db, row, principal))


@router.get("/tickets/{ref}/body-revisions")
def ticket_body_revisions(
    ref: str,
    state: StateDep,
    shows: ShowsOutside,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    """CL-319: the previous descriptions of a ticket, newest first (who replaced each, and when)."""
    from crewhub_loops.domain import body_revisions

    ticket = ticket_service.get_ticket(state.db, ref)
    ident = str(ticket["id"])
    marked = ident in outside.tickets(state.db, [ident])
    revisions = body_revisions.list_revisions(state.db, ident, limit)
    refuse_unmarked(shows, marked)
    return {"revisions": revisions, "fromOutside": marked}


@router.get("/tickets/{ref}/body-revisions/{revision_id}")
def ticket_body_revision(
    ref: str,
    revision_id: Annotated[int, Path(ge=1, le=2**63 - 1)],  # SQLite's integer range
    state: StateDep,
    shows: ShowsOutside,
) -> dict[str, Any]:
    """CL-319: one previous description, whole (the envelope and its markdown)."""
    from crewhub_loops.domain import body_revisions

    ticket = ticket_service.get_ticket(state.db, ref)
    ident = str(ticket["id"])
    marked = ident in outside.tickets(state.db, [ident])
    revision = body_revisions.get_revision(state.db, ident, revision_id)
    refuse_unmarked(shows, marked)
    return {"revision": revision, "fromOutside": marked}


@router.get("/tickets/{ref}/history")
def ticket_history(
    state: StateDep,
    principal: PrincipalDep,
    shows: ShowsOutside,
    ref: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
) -> HistoryResponse:
    rows, values, next_cursor = history_service.list_history(
        state.db, ref, limit=limit, cursor=cursor, hide_answers=principal.reader or principal.viewer
    )
    lookup = Lookup(state.db)
    names = NamesThen(state.db, {row["actor_id"] for row in rows})
    items = [
        HistoryItem(
            actor=lookup.then(row["actor_id"], row["ts"], names),
            field=row["field"],
            old=old,
            new=new,
            from_outside=marked,
            ts=row["ts"],
        )
        for row, (old, new), marked in zip(
            rows, values, outside.changes(state.db, rows, values), strict=True
        )
    ]
    refuse_unmarked(shows, any(item.from_outside for item in items))
    return HistoryResponse(history=items, next_cursor=next_cursor)


def _progress_item(lookup: Lookup, row: sqlite3.Row) -> ProgressItem:
    return ProgressItem(
        id=row["id"],
        agent=lookup.require_principal(row["agent_id"]),
        kind=row["kind"],
        text=progress_service.display_text(row),
        worker=row["worker"],
        source=row["source"],
        created_at=row["created_at"],
        ticket_key=row["ticket_key"] if "ticket_key" in row.keys() else None,  # noqa: SIM118
    )


@router.get("/tickets/{ref}/progress")
def ticket_progress(
    state: StateDep,
    ref: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
) -> ProgressResponse:
    """The agents' short status lines on the ticket, newest first."""
    rows, next_cursor = progress_service.list_progress(state.db, ref, limit=limit, cursor=cursor)
    lookup = Lookup(state.db)
    return ProgressResponse(
        progress=[_progress_item(lookup, r) for r in rows], next_cursor=next_cursor
    )


@router.post("/tickets/{ref}/progress", status_code=201)
def add_ticket_progress(
    state: StateDep,
    ref: str,
    body: ProgressRequest,
    principal: Annotated[Principal, Depends(require_agent_role("lead"))],
    response: Response,
) -> ProgressCreated:
    """An explicit milestone from a lead agent (`crewhub ticket progress`). The same line as the
    last one is answered 200 with that entry; a second update within 3 minutes is 429
    `progress_rate` (a `done`/`question` of a kind other than the last entry's: 60 s)."""
    with write_tx(state.db, state.bus) as tx:
        result = progress_service.record_explicit(
            tx, ref, principal.id, body.text, body.kind, addressee=body.addressee
        )
    row = result.row or result.same
    # A rate-limited question can still change the wait. Report the committed outcome.
    if result.wait:
        raise progress_service.rate_limited(
            result.wait, waiting_on=result.waiting_on_id, wait_changed=result.wait_changed
        )
    assert row is not None
    if result.row is None:
        response.status_code = 200
    lookup = Lookup(state.db)
    waiting_on = (
        lookup.require_principal(result.waiting_on_id) if result.waiting_on_id is not None else None
    )
    return ProgressCreated(
        progress=_progress_item(lookup, row),
        waiting_on=waiting_on,
        wait_changed=result.wait_changed,
    )
