"""Comments on a ticket (PLAN §2); the ticket-scoped link routes live in `links`."""

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from crewhub_loops.api.bodies import require_sanitized
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import comments_out
from crewhub_loops.api.shows_outside import ShowsOutside, refuse_unmarked
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.comments import (
    CommentResponse,
    CommentsResponse,
    CreateCommentRequest,
    EraseCommentRequest,
    PatchCommentRequest,
    ReadMarkRequest,
    ReadMarkResponse,
)
from crewhub_loops.domain import comment_erase, ticket_reads, typed_text
from crewhub_loops.domain import comments as comment_service
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.domain.tx import Tx
from crewhub_loops.uploads import RemovedFiles, attachment_hook, bind, removal

MOUNT_ORDER = 410  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "builder_read": [
        ("GET", "/api/tickets/{ref}/comments", "ticket"),
    ],
    "viewer_read": [
        ("GET", "/api/tickets/{ref}/comments"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])


@router.get("/tickets/{ref}/comments")
def list_comments(
    state: StateDep,
    principal: PrincipalDep,
    shows: ShowsOutside,
    ref: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    hide_grill: Annotated[bool, Query(alias="hideGrill")] = False,
    order: Literal["oldest", "newest"] = "oldest",
) -> CommentsResponse:
    rows, next_cursor, remaining = comment_service.list_comments(
        state.db,
        ref,
        limit=limit,
        cursor=cursor,
        hide_grill=hide_grill,
        newest_first=order == "newest",
        hide_answers=principal.reader
        or principal.viewer,  # an outside bot or page: never a person's answers
    )
    mark = (  # CL-524: only a signed-in person has a read mark
        ticket_reads.get_mark(
            state.db, principal.id, str(ticket_service.get_ticket(state.db, ref)["id"])
        )
        if principal.is_human
        else None
    )
    shown = comments_out(state.db, rows, principal)
    refuse_unmarked(
        shows, any(c.from_outside or any(a.from_outside for a in c.attachments) for c in shown)
    )
    return CommentsResponse(
        comments=shown,
        next_cursor=next_cursor,
        remaining_threads=remaining,
        read_up_to=mark,
    )


@router.post("/tickets/{ref}/read")
def mark_read(
    state: StateDep,
    ref: str,
    body: ReadMarkRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> ReadMarkResponse:
    """CL-524: the signed-in person has read the comments up to `upTo` (the `seq` of the newest one
    seen). Only a person: an agent, a reader key and a viewer get 403. The mark only moves forward;
    a ticket that does not exist is the comments' own 404."""
    ticket = ticket_service.get_ticket(state.db, ref)
    return ReadMarkResponse(
        read_up_to=ticket_reads.set_mark(state.db, principal.id, ticket, body.up_to)
    )


@router.post("/tickets/{ref}/comments", status_code=201)
def create_comment(
    state: StateDep,
    ref: str,
    body: CreateCommentRequest,
    principal: PrincipalDep,
) -> CommentResponse:
    ticket_id = str(ticket_service.get_ticket(state.db, ref)["id"])
    sanitized = require_sanitized(body, hook=attachment_hook(state.db, principal.id, ticket_id))
    assert sanitized.envelope is not None
    ids = [*sanitized.attachment_ids, *body.attachment_ids]

    def bind_attachments(tx: Tx, comment: sqlite3.Row) -> None:
        bind(tx, str(comment["ticket_id"]), str(comment["id"]), ids, principal)

    stays: list[bool] = []
    row = comment_service.create_comment(
        state.db,
        state.bus,
        ref,
        actor_id=principal.id,
        body=sanitized.envelope,
        body_text=sanitized.body_text,
        parent_id=body.parent_id,
        extra=bind_attachments,
        check_typed=typed_text.check_typed(
            typed_text.rich("comment", sanitized.doc, sanitized.body_text)
        ),
        when_it_stays=stays.append,
    )
    return CommentResponse(
        comment=comments_out(state.db, [row], principal)[0],
        stays_in_review=bool(stays),
        asker_goes_on=any(stays),
    )


@router.patch("/comments/{comment_id}")
def patch_comment(
    state: StateDep,
    comment_id: str,
    body: PatchCommentRequest,
    principal: PrincipalDep,
) -> CommentResponse:
    ticket_id = str(comment_service.get_comment(state.db, comment_id)["ticket_id"])
    removed = RemovedFiles()
    hook = attachment_hook(state.db, principal.id, ticket_id, removed)
    sanitized = require_sanitized(body, hook=hook)
    assert sanitized.envelope is not None

    def bind_attachments(tx: Tx, comment: sqlite3.Row) -> None:
        ids = removed.without(sanitized.attachment_ids)
        bind(tx, str(comment["ticket_id"]), comment_id, ids, principal)

    row = comment_service.update_comment(
        state.db,
        state.bus,
        comment_id,
        actor_id=principal.id,
        body=sanitized.envelope,
        body_text=sanitized.body_text,
        before=removed.check,
        extra=bind_attachments,
        check_typed=typed_text.check_typed(
            typed_text.rich("comment", sanitized.doc, sanitized.body_text)
        ),
    )
    return CommentResponse(comment=comments_out(state.db, [row], principal)[0])


@router.delete("/comments/{comment_id}", status_code=204)
def delete_comment(
    comment_id: str,
    principal: PrincipalDep,
    state: StateDep,
    files: Literal["keep", "remove", "ask"] = "keep",
) -> Response:
    """`files`: what happens to the files of the comment. `keep`: they stay on the ticket. `remove`:
    they go too, except one that another text of the ticket also shows. `ask` (the command line,
    when nobody said what should happen): with files nothing is deleted, and the answer names them.
    The header says how many files went; a server that does not know this choice sends none."""
    keys: list[str] = []

    def choose(tx: Tx, comment: sqlite3.Row) -> None:
        if files == "keep":
            return
        rows = removal.files_of(tx, comment_id=str(comment["id"]))
        if files == "ask" and rows:
            names = [str(r["filename"]) for r in rows]
            raise ApiError(
                "validation_error",
                "This comment has files. Nothing was deleted. Say what happens to them.",
                {"field": "files", "files": names},
            )
        who = removal.Who(principal.id, principal.is_admin)
        keys.extend(removal.remove_with_comment(tx, rows, who))

    comment_service.delete_comment(
        state.db,
        state.bus,
        comment_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        files=choose,
    )
    removal.drop(state.settings.uploads_dir, keys)
    return Response(status_code=204, headers={"X-Crewhub-Files-Removed": str(len(keys))})


@router.post("/comments/{comment_id}/erase", status_code=204)
def erase_comment(
    comment_id: str,
    body: EraseCommentRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> None:
    """What is kept of a deleted comment, or what a comment said before it was edited: for good
    (CL-967)."""
    comment_erase.erase_comment(
        state.db,
        state.bus,
        comment_id,
        principal=principal,
        what=body.what,
        edited_at=body.edited_at,
    )
