"""Dashboard activity feed: recent events, newest first, filterable, cursor-paged (PLAN §2)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from crewhub_loops.api.serializers import Lookup, envelopes
from crewhub_loops.api.shows_outside import ShowsOutside
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep, require_human, require_user
from crewhub_loops.contracts.activity import (
    ActivityActorKind,
    ActivityFeed,
    ActivityItem,
    ActivityType,
    LastComment,
    TicketContext,
    TicketContextResponse,
    WaitingQuestion,
)
from crewhub_loops.contracts.common import PrincipalRef
from crewhub_loops.domain import activity as activity_service
from crewhub_loops.domain import outside, waits

MOUNT_ORDER = 500  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


@router.get("/activity")
def activity(
    state: StateDep,
    principal: PrincipalDep,
    shows: ShowsOutside,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: str | None = None,
    project: Annotated[list[str] | None, Query()] = None,
    types: Annotated[list[ActivityType] | None, Query()] = None,
    actor_kind: Annotated[list[ActivityActorKind] | None, Query(alias="actorKind")] = None,
    exclude_system: Annotated[bool, Query(alias="excludeSystem")] = False,
) -> ActivityFeed:
    rows, next_cursor = activity_service.list_activity(
        state.db,
        limit=limit,
        cursor=cursor,
        projects=project or (),
        types=types or (),
        actor_kinds=actor_kind or (),
        exclude_system=exclude_system,
        viewer_id=principal.id,
    )
    detail = activity_service.details(state.db, rows)
    items = []
    sent = envelopes(state.db, rows, state.public_url(), viewer_id=principal.id)
    for env, row in zip(sent, rows, strict=True):
        d = detail[int(row["seq"])]
        items.append(
            ActivityItem(
                **env.model_dump(),
                # left out, not refused: one such comment would close the whole list
                excerpt=d.excerpt if shows or not d.excerpt_from_outside else None,
                excerpt_from_outside=d.excerpt_from_outside,
                change=d.change,
                report=d.report,
                system_code=d.system_code,  # type: ignore[arg-type]
            )
        )
    return ActivityFeed(items=items, next_cursor=next_cursor)


@router.get("/activity/context", dependencies=[Depends(require_human)])
def ticket_context(
    principal: PrincipalDep,
    state: StateDep,
    ticket: Annotated[list[str], Query(max_length=100)],
) -> TicketContextResponse:
    """Last comment, waiting-since and the question asked of the caller, for tickets by id (the
    Waiting page): batched, no N+1. The question is only ever the caller's own (CL-142)."""
    last, waiting, tickets = activity_service.ticket_context(state.db, ticket)
    asked = waits.latest_questions(state.db, principal.id, ticket)
    lookup = Lookup(state.db)
    wanted = {str(c["author_id"]) for c in last.values()} | {
        str(h["actor_id"]) for h in waiting.values()
    }
    wanted |= {str(t["created_by"]) for t in tickets.values()}
    wanted |= {q.author_id for q in asked.values()}
    for p in activity_service.principals(state.db, sorted(wanted)):
        lookup.principals[str(p["id"])] = PrincipalRef(
            id=p["id"], kind=p["kind"], display_name=p["display_name"]
        )
    theirs = outside.comments(state.db, (c["id"] for c in last.values()))
    items = []
    for tid in dict.fromkeys(ticket):
        comment, set_by, row = last.get(tid), waiting.get(tid), tickets.get(tid)
        author = None if comment is None else lookup.principal(str(comment["author_id"]))
        # Who waits: whoever set `waitingOn`; a ticket created already waiting has no such change,
        # so its creator and creation time.
        by, since = None, None
        if set_by is not None and set_by["new"] is not None:
            by, since = lookup.principal(str(set_by["actor_id"])), str(set_by["ts"])
        elif row is not None:
            by, since = lookup.principal(str(row["created_by"])), str(row["created_at"])
        ask = asked.get(tid)
        asker = None if ask is None else lookup.principal(ask.author_id)
        question = (
            None
            if ask is None or asker is None
            else WaitingQuestion(text=ask.text, by=asker, at=ask.at)
        )
        items.append(
            TicketContext(
                ticket_id=tid,
                last_comment=None
                if comment is None or author is None
                else LastComment(
                    author=author,
                    excerpt=activity_service.excerpt(comment["body_text"]),
                    from_outside=str(comment["id"]) in theirs,
                    at=comment["created_at"],
                ),
                waiting_by=by,
                waiting_since=since,
                question=question,
            )
        )
    return TicketContextResponse(items=items)
