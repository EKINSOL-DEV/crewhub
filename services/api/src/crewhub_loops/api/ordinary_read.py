"""CL-315: may this caller read the thing it was refused to change?

Asked by the road of an ordinary read, never by a rule of its own: the same caller, with the same
key and headers, as if it asked for the GET of that thing. First what every route asks
(`scoped_principal` over `current_principal`: the tables of the limited keys, their projects, the
scope of the key), then what that GET itself refuses. Any no, and any fault, is no: the refusal
then says what it says for a thing that is not there."""

import logging
import sqlite3
from types import SimpleNamespace
from typing import Any

from fastapi import Request

from crewhub_loops.auth.deps import Principal, current_principal, scoped_principal

log = logging.getLogger(__name__)

# How a write names its target (`auth/write_boundary.COVERED`) -> the GET that reads it.
READS = {
    "ticket": "/api/tickets/{ref}",
    "comment": "/api/tickets/{ref}/comments",
    "milestone": "/api/milestones/{ref}",
    "release": "/api/releases/{release_id}",
    "project_slug": "/api/projects/{slug}",
    "project_id": "/api/projects/{slug}",
    "body_project": "/api/projects/{slug}",
}

# Threads (CL-969): who is not of the project may not learn that a thread, or Threads itself, is
# there. So its refusal never gives the reason, not even to who can read the project.
NEVER_SAID = frozenset({"thread", "threads_slug"})


def asked_as(
    request: Request, principal: Principal, method: str, template: str, params: dict[str, str]
) -> Request:
    """The request `method template` by the same caller, to ask a guard about. Nobody answers it. A
    state of its own: nothing that this request already settled counts for it, and it leaves
    nothing behind."""
    path = template.format(**params)
    scope = {
        **request.scope,
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "path_params": params,
        "route": SimpleNamespace(path=template),
        "state": {"principal": principal},
    }
    return Request(scope)


def can_read(
    request: Request, reader: Any, principal: Principal, how: str, slug: str, ticket: Any
) -> bool:
    try:
        return _can_read(request, reader, principal, how, slug, ticket)
    except Exception as exc:  # noqa: BLE001 - every no and every fault gives the old answer
        log.info("the reason of a refusal is left out: %s", type(exc).__name__)
        return False


def _can_read(
    request: Request,
    reader: Any,
    principal: Principal,
    how: str,
    slug: str,
    ticket: sqlite3.Row | None,
) -> bool:
    from crewhub_loops.api.serializers import comments_out, ticket_detail
    from crewhub_loops.api.shows_outside import refuse_unmarked, shows_outside
    from crewhub_loops.domain.milestones import get_active_milestone
    from crewhub_loops.domain.projects import get_project
    from crewhub_loops.domain.releases import get_active_release

    if how in NEVER_SAID:
        return False
    template = READS[how]
    params = {
        "ref": str(ticket["id"]) if ticket is not None else str(request.path_params.get("ref", "")),
        "release_id": str(request.path_params.get("release_id", "")),
        "slug": slug,
    }
    names = {name for name in params if "{" + name + "}" in template}
    asked = asked_as(request, principal, "GET", template, {n: params[n] for n in names})
    scoped_principal(asked, current_principal(asked))
    shows = shows_outside(asked, principal)
    if ticket is not None:
        refuse_unmarked(shows, ticket_detail(reader, ticket).from_outside)
    if how == "comment":
        row = reader.query_one(
            "SELECT * FROM comments WHERE id = ? AND deleted_at IS NULL",
            (request.path_params["comment_id"],),
        )
        if row is None:
            return False
        [comment] = comments_out(reader, [row])
        files = any(file.from_outside for file in comment.attachments)
        refuse_unmarked(shows, comment.from_outside or files)
    elif how == "milestone":
        get_active_milestone(reader, params["ref"])
    elif how == "release":
        get_active_release(reader, params["release_id"])
    elif ticket is None:
        get_project(reader, slug)
    return True
