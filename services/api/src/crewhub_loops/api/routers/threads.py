"""Threads (CL-969). Who may what is decided in the domain (`domain/threads.py`); whoever may not
see a thread or its project hears what an unknown id gives.

    GET    /api/threads                       R  of every own project, or of one; last active first
    POST   /api/threads/search                R  those with these words, the best first
    GET    /api/threads/{thread_id}           R  one, with its messages after a number
    POST   /api/projects/{slug}/threads       W  open one, with its first message
    POST   /api/threads/{thread_id}/messages  W  write in it
    POST   /api/threads/{thread_id}/read      W  mark as read up to a number
    POST   /api/threads/{thread_id}/close     W  nobody writes in it any more
    POST   /api/threads/{thread_id}/reopen    W  and again they can
    POST   /api/threads/{thread_id}/messages/{number}/erase  W  its text, for good (an admin)
    POST   /api/threads/{thread_id}/title/erase              W  the title, for good (an admin)"""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.serializers import Lookup
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.comments import Erased
from crewhub_loops.contracts.threads import (
    CloseThreadRequest,
    OpenThreadRequest,
    ReadThreadRequest,
    SearchThreadsRequest,
    SearchThreadsResponse,
    ThreadClosedOut,
    ThreadFoundOut,
    ThreadMessageOut,
    ThreadMessagesResponse,
    ThreadOut,
    ThreadResponse,
    ThreadsResponse,
    WriteThreadRequest,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comment_erase, thread_erase, thread_search
from crewhub_loops.domain import threads as service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project

MOUNT_ORDER = 425  # CL-592.1: where create_app mounts this router
BOUNDARY_EXEMPT = {"read_only_validate": [("POST", "/api/threads/search")]}


def installed(state: StateDep) -> None:
    """Without its package Threads is off everywhere, also where the switch was left on. Everybody
    hears the same, so it says nothing about a thread or a project."""
    registry = state.services.get("plugins")
    if registry is None or registry.get(service.ID) is None:
        raise service.off()


router = APIRouter(
    prefix="/api",
    dependencies=[Depends(require_user), Depends(write_boundary), Depends(installed)],
)


def _found(reader: Reader, thread_id: str, number: int | None) -> ThreadFoundOut | None:
    if number is None:
        return None
    [row], _ = service.messages(reader, thread_id, after=number - 1, limit=1)
    return ThreadFoundOut(number=number, spoken=row["spoken"], outside=bool(row["outside"]))


def _erased(lookup: Lookup, by: str | None, at: str | None) -> Erased | None:
    return Erased(by=lookup.require_principal(by).display_name, at=at) if by and at else None


def _out(
    db: Database,
    principal: Principal,
    rows: list[sqlite3.Row],
    found: dict[str, int] | None = None,
) -> list[ThreadOut]:
    lookup = Lookup(db)
    # asked once for each project, however many threads there are
    closes = {p: service.can_close(db, principal, p) for p in {row["project_id"] for row in rows}}
    last = {row["id"]: service.messages(db, row["id"], limit=1)[0][0] for row in rows}
    return [
        ThreadOut(
            id=row["id"],
            project=lookup.project(row["project_id"]),
            title=row["title"],
            title_erased=_erased(lookup, row["title_erased_by"], row["title_erased_at"]),
            author=lookup.require_principal(row["author_id"]),
            created_at=row["created_at"],
            last_message_at=row["last_message_at"],
            messages=row["messages"],
            last_author=lookup.require_principal(last[row["id"]]["author_id"]),
            last_spoken=last[row["id"]]["spoken"],
            last_erased=last[row["id"]]["erased_at"] is not None,
            closed=ThreadClosedOut(
                by=lookup.require_principal(row["closed_by"]), at=row["closed_at"]
            )
            if row["closed_at"]
            else None,
            can_close=closes[row["project_id"]],
            can_erase=comment_erase.may(principal) and not row["project_archived"],
            unread=row["unread"],
            read_to=row["read_to"],
            outside=service.outside_reads(db, row["project_id"]),
            started_outside=bool(row["started_outside"]),
            lead=lookup.require_principal(row["lead_id"]),
            lead_told=service.lead_told(db, row),
            lead_read_to=row["lead_read_to"],
            found=_found(db, row["id"], (found or {}).get(row["id"])),
        )
        for row in rows
    ]


def _one(db: Database, principal: Principal, thread_id: str) -> ThreadOut:
    return _out(db, principal, [service.shown(db, principal, thread_id)])[0]


@router.get("/threads")
def list_threads(
    principal: PrincipalDep,
    state: StateDep,
    project: str | None = None,
    unread: bool = False,
    closed: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=service.LIST_MAX)] = 20,
    cursor: str | None = None,
) -> ThreadsResponse:
    rows, following = service.list_threads(
        state.db,
        principal,
        slug=project,
        unread=unread,
        closed=closed,
        limit=limit,
        cursor=cursor,
    )
    outside = project is not None and service.outside_reads(
        state.db, str(get_project(state.db, project)["id"])
    )
    return ThreadsResponse(
        threads=_out(state.db, principal, rows), next_cursor=following, outside=outside
    )


@router.post("/threads/search")
def search(
    body: SearchThreadsRequest, principal: PrincipalDep, state: StateDep
) -> SearchThreadsResponse:
    """Changes nothing. A POST, so that the words stand in no address: what stands in front of the
    server can keep those, and an erased text would live on there."""
    found = thread_search.search(
        state.db, principal, body.words, slug=body.project, unread=body.unread, limit=body.limit
    )
    return SearchThreadsResponse(
        threads=_out(state.db, principal, found.rows, found.messages),
        more=found.more,
        complete=found.complete,
    )


@router.get("/threads/{thread_id}")
def get_thread(
    thread_id: str,
    principal: PrincipalDep,
    state: StateDep,
    after: Annotated[int | None, Query(ge=0, le=2**53)] = None,
    limit: Annotated[int, Query(ge=1, le=service.MESSAGES_MAX)] = 50,
) -> ThreadMessagesResponse:
    """Without `after` the last messages. Reading it here marks nothing as read."""
    thread = _one(state.db, principal, thread_id)  # first who may read it
    rows, more = service.messages(state.db, thread_id, after=after, limit=limit)
    lookup = Lookup(state.db)
    return ThreadMessagesResponse(
        thread=thread,
        messages=[
            ThreadMessageOut(
                number=row["number"],
                author=lookup.require_principal(row["author_id"]),
                outside=bool(row["outside"]),
                spoken=row["spoken"],
                longer=row["longer"],
                created_at=row["created_at"],
                erased=_erased(lookup, row["erased_by"], row["erased_at"]),
            )
            for row in rows
        ],
        more=more,
    )


@router.post("/projects/{slug}/threads", status_code=201)
def open_thread(
    slug: str, body: OpenThreadRequest, principal: PrincipalDep, state: StateDep
) -> ThreadResponse:
    message = service.said(body.spoken, body.longer, body.client_id)
    thread_id = service.open_thread(
        state.db, state.bus, slug, principal, title=body.title, message=message
    )
    return ThreadResponse(thread=_one(state.db, principal, thread_id))


@router.post("/threads/{thread_id}/messages", status_code=201)
def write(
    thread_id: str, body: WriteThreadRequest, principal: PrincipalDep, state: StateDep
) -> ThreadResponse:
    message = service.said(body.spoken, body.longer, body.client_id)
    service.write(state.db, state.bus, thread_id, principal, message=message)
    return ThreadResponse(thread=_one(state.db, principal, thread_id))


@router.post("/threads/{thread_id}/read", status_code=204)
def mark_read(
    thread_id: str, body: ReadThreadRequest, principal: PrincipalDep, state: StateDep
) -> Response:
    service.mark_read(
        state.db, thread_id, principal, read_from=body.read_from, read_to=body.read_to
    )
    return Response(status_code=204)


@router.post("/threads/{thread_id}/close")
def close(
    thread_id: str, body: CloseThreadRequest, principal: PrincipalDep, state: StateDep
) -> ThreadResponse:
    service.close(state.db, state.bus, thread_id, principal, seen=body.seen)
    return ThreadResponse(thread=_one(state.db, principal, thread_id))


@router.post("/threads/{thread_id}/reopen")
def reopen(thread_id: str, principal: PrincipalDep, state: StateDep) -> ThreadResponse:
    service.close(state.db, state.bus, thread_id, principal, seen=None)
    return ThreadResponse(thread=_one(state.db, principal, thread_id))


HumanDep = Annotated[Principal, Depends(require_human)]


@router.post("/threads/{thread_id}/messages/{number}/erase", status_code=204)
def erase_message(thread_id: str, number: int, principal: HumanDep, state: StateDep) -> None:
    thread_erase.erase_message(state.db, state.bus, thread_id, number, principal)


@router.post("/threads/{thread_id}/title/erase", status_code=204)
def erase_title(thread_id: str, principal: HumanDep, state: StateDep) -> None:
    thread_erase.erase_title(state.db, state.bus, thread_id, principal)
