"""The builder key (CL-120): one shared READ-ONLY key for the builders (dev-N), the agent
flagged `is_builder_reader`.

What it opens is an exact table of (method, route template) and nothing else: a ticket, its
comments and history, the tickets of one project, the rules of a project or a ticket, an
attachment. Every other route and method is 403, so a route added tomorrow is closed to it until
it is listed here. What it may read is limited to the projects the principal is a member of
(`agent_projects`); a ticket, project or attachment outside them answers the same 404 as one
that does not exist. The check runs where every route reads its caller (`current_principal`),
before the route.

The label a builder sends (`Crewhub-Builder`, its own name) is self-declared: it is logged and
never used for a right.
"""

import logging
import re
from dataclasses import dataclass
from functools import cache
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from crewhub_loops.api.errors import ApiError
from crewhub_loops.ids import parse_ticket_ref

log = logging.getLogger(__name__)

LABEL_HEADER = "crewhub-builder"
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


# (method, route template) -> how the project of the read is found. The table and the mounted
# GET routes are one set (`assert_builder_routes`). CL-592.1: each router file declares its own in
# `ACCESS["builder_read"]` (the comments of every entry went with it); `api/declare.py` joins them.
@cache
def builder_read_routes() -> dict[tuple[str, str], str]:
    from crewhub_loops.api.declare import access_tables

    return {(method, path): how for method, path, how in access_tables()["builder_read"]}


# CL-497 S5c: the ONE exception to "the builder key only reads" (the coordinator): the two routes a
# builder uses on a scheduled run delivered to its lane. `kind` "run": the run must belong to a
# member project. The handler binds the rest (the run's lane equals the `Crewhub-Builder` label, the
# delivery was forwarded, finish once; `domain/scheduled_tasks._own_run`). They are NOT in the
# reader table (an external reader key never reaches them) and they write nothing but the run's
# own state and one audit row. CL-592.1: declared in `ACCESS["builder_run"]` of the scheduled-runs
# router; `_BUILDER_RUN_WRITES` in `api/security.py` stays the central pin of exactly these two.
@cache
def builder_run_routes() -> dict[tuple[str, str], str]:
    from crewhub_loops.api.declare import access_tables

    return {(method, path): how for method, path, how in access_tables()["builder_run"]}


# CL-313: the READER key (an external agent the owner made read-only) opens the builder's table
# MINUS the attachment bytes: a screenshot leaves the machine for a vendor, so a bot does not get
# them (the coordinator). The same member rule, the same 404, the same redaction.
ATTACHMENT_ROUTE = ("GET", "/api/attachments/{attachment_id}/raw")


@cache
def reader_read_routes() -> dict[tuple[str, str], str]:
    return {key: kind for key, kind in builder_read_routes().items() if key != ATTACHMENT_ROUTE}


# What a reader's table may never list, whatever is mounted (`assert_reader_routes`): direct
# messages, people, agents and their keys, owner requests and delegations, events and activity,
# deliveries, lanes, hosts, deploys, tools.
READER_NEVER_PREFIXES = (
    "/api/dm",
    "/api/users",
    "/api/principals",
    "/api/agents",
    "/api/cli-logins",
    "/api/owner-requests",
    "/api/delegations",
    "/api/events",
    "/api/activity",
    "/api/deliveries",
    "/api/lanes",
    "/api/hosts",
    "/api/deploys",
    "/api/team",
    "/api/me",
    "/api/tools",
)


# L1 (CrewHub World): the VIEWER key (an external agent the owner made look-only) opens what a
# page that watches the installation needs and NOTHING else: the projects, a project, its board,
# its features, milestones and releases, the team, the agents, the principals (ids, kinds and
# display names: the same three words every event and ticket already carries), the watchdog,
# tickets and what hangs under them, its own principal, the events and their stream (the list
# CrewHub World's host reads: `apps/host/src/allowList.ts` LOOPS_READS over there). Every write
# is outside the table by construction (there is no non-GET entry), so the key never reaches
# `scoped_principal` with a write. The whole installation: a viewer is not scoped by member
# projects (the board and the projects list have no member rule, and the page shows them all);
# what the owner limits is which installation it gets a key of. What it does not get, on
# purpose: a person's grill answers (`/grill`, and the comments and history leave them out as
# for the reader), the attachment bytes, a person's account, an agent's keys and reads,
# deliveries, lanes, hosts, deploys, the project rules and its admin routes.
# The chat (L1, round 12: "chat from the world"): the viewer READS the chat the owner sees, the
# three DM reads below (the threads, a thread's messages, one message) and the `dm.*` events on
# the stream (`event_visibility_sql`). loops has no per-person thread (a thread is one agent's
# conversation with the people, and every admin reads every thread), so what the viewer sees is
# exactly what the owner sees in the dock: every thread, every message. It never speaks: a send, a
# reply, a mark-read and the pinned chat heads (`/api/me/bubbles`) stay a person's or the agent's.
# CL-592.1: declared in `ACCESS["viewer_read"]` of the router that owns each route.
@cache
def viewer_read_routes() -> frozenset[tuple[str, str]]:
    from crewhub_loops.api.declare import access_tables

    return frozenset((method, path) for method, path in access_tables()["viewer_read"])


# What a viewer's table may never list, whatever is mounted (`assert_viewer_routes`): the
# reader's list minus the five it exists for (`/api/agents`, `/api/team`, `/api/events`,
# `/api/principals` and the three DM reads exactly), plus everything UNDER agents and team (keys,
# reads, changes, the queue, the snapshot writes), the chat's writes (the reply, the read cursor;
# a send shares its path with the thread's read and is outside the table as a POST), the
# attachments and a person's grill answers.
VIEWER_NEVER_PREFIXES = (
    "/api/dm/messages/{message_id}/reply",
    "/api/dm/threads/{agent}/read",
    "/api/users",
    "/api/agents/",
    "/api/cli-logins",
    "/api/owner-requests",
    "/api/delegations",
    "/api/activity",
    "/api/deliveries",
    "/api/lanes",
    "/api/hosts",
    "/api/deploys",
    "/api/team/",
    "/api/me",
    "/api/tools",
    "/api/attachments",
    "/api/tickets/{ref}/grill",
)


def label_of(request: Request) -> str:
    """What the builder says it is, or `unlabelled` (absent, not a plain name). For the log."""
    value = request.headers.get(LABEL_HEADER, "")
    return value if LABEL_RE.fullmatch(value) else "unlabelled"


def member_projects(db: Any, principal_id: str) -> set[str]:
    rows = db.query("SELECT project_id FROM agent_projects WHERE agent_id = ?", (principal_id,))
    return {str(r["project_id"]) for r in rows}


@dataclass(frozen=True)
class _Limited:
    """The caller of `check_builder_read` as `sees_project` reads it: a builder or a reader key."""

    id: str
    builder_reader: bool
    reader: bool


def sees_project(
    db: Any, principal: Any, project_id: str, *, members: set[str] | None = None
) -> bool:
    """CL-675: may this caller read what belongs to this project? The rule of a READ: a person, a
    lead's key and a viewer key read every project; a builder or a reader key only its member
    projects (outside them a read answers the 404 of a missing thing, `check_builder_read`). For a
    route whose object leads to a project (a link by id) and that answers like a missing object
    when this says no. A key class limited to some projects later is added here.

    `members` (the outside review on #1406): the caller's member projects as ONE snapshot of the
    request, taken by the caller (`check_builder_read` takes it once and passes it to each of its
    checks, so one request is judged against one set, also when a membership changes meanwhile);
    None reads it here."""
    if not (principal.builder_reader or principal.reader):
        return True
    if members is None:
        members = member_projects(db, principal.id)
    return project_id in members


def _foreign_keys(db: Any, members: set[str], keys: set[str]) -> set[str]:
    """Of these ticket keys, the ones that belong to a project the builder is not a member of."""
    if not keys:
        return set()
    marks = ",".join("?" * len(keys))
    rows = db.query(
        f"SELECT key, project_id FROM tickets WHERE key IN ({marks})",  # noqa: S608 (marks only)
        tuple(keys),
    )
    return {str(r["key"]) for r in rows if str(r["project_id"]) not in members}


def redact_tickets(db: Any, members: set[str], tickets: list[dict[str, Any]]) -> None:
    """In place, for what a ticket says about OTHER tickets: a shared key is broader than a person,
    so a ticket of a project the builder is not a member of is its key and nothing else. A blocker
    or blocked ticket becomes `{key}` (no id, title, status, flags); a link of type `ticket` to one
    keeps its `ref` and loses the title and status it carries."""
    keys: set[str] = set()
    for t in tickets:
        keys |= {str(r["key"]) for f in ("blockedBy", "blocking") for r in t.get(f) or []}
        keys |= {str(ln["ref"]) for ln in t.get("links") or [] if ln.get("type") == "ticket"}
    foreign = _foreign_keys(db, members, keys)
    for t in tickets:
        for field in ("blockedBy", "blocking"):
            if field in t:
                t[field] = [{"key": r["key"]} if r["key"] in foreign else r for r in t[field]]
        for ln in t.get("links") or []:
            if ln.get("type") == "ticket" and ln.get("ref") in foreign:
                ln["title"] = None
                ln["status"] = None


def builder_view(db: Any, principal_id: str, response: BaseModel) -> JSONResponse:
    """The response of a ticket route as the builder sees it: the same JSON, with other projects'
    tickets reduced to their keys (`redact_tickets`)."""
    data = jsonable_encoder(response, by_alias=True)
    rows = [data["ticket"]] if "ticket" in data else list(data.get("tickets") or [])
    redact_tickets(db, member_projects(db, principal_id), rows)
    return JSONResponse(data)


def _ticket_project(request: Request, ref: str) -> str | None:
    parsed = parse_ticket_ref(ref)
    if parsed is None:
        return None
    column = "id" if parsed[0] == "id" else "key"
    row = request.app.state.chl.db.query_one(
        f"SELECT project_id FROM tickets WHERE {column} = ?",  # noqa: S608 (one of two literals)
        (parsed[1],),
    )
    return None if row is None else str(row["project_id"])


def _attachment_project(request: Request, attachment_id: str) -> str | None:
    row = request.app.state.chl.db.query_one(
        "SELECT t.project_id FROM attachments a JOIN tickets t ON t.id = a.ticket_id"
        " WHERE a.id = ? AND a.deleted_at IS NULL",
        (attachment_id,),
    )
    return None if row is None else str(row["project_id"])


def _project_by_slug(request: Request, slug: str) -> str | None:
    row = request.app.state.chl.db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    return None if row is None else str(row["id"])


def limited_bearer(request: Request) -> Any:
    """The identity of a bearer token that is the builder key or a READER key, found by a plain read
    (no failure counted, no `last_used_at`), else None. The guard asks it of a PUBLIC route
    (`/api/health` runs a notifier that can write), where `current_principal` never runs."""
    from crewhub_loops.auth.deps import _parse_bearer, auth_service

    header = request.headers.get("authorization")
    token = None if header is None else _parse_bearer(header)
    service = auth_service(request)
    if token is None or service is None:
        return None
    identity = service.keys.lookup(token)
    return (
        identity
        if identity is not None and (identity.builder_reader or identity.reader or identity.viewer)
        else None
    )


def _slug_of(request: Request, project_id: str) -> str | None:
    row = request.app.state.chl.db.query_one(
        "SELECT slug FROM projects WHERE id = ?", (project_id,)
    )
    return None if row is None else str(row["slug"])


def check_viewer_read(request: Request) -> None:
    """Refuse (403) every route and method that is not in the viewer's table (L1). No member rule:
    the viewer reads the whole installation. The request is logged like a reader's (`deps` left
    `request.state.reader_log`; `api/security.py` writes the row after the response)."""
    route = request.scope.get("route")
    template = getattr(route, "path", None) or ""
    if (request.method, template) not in viewer_read_routes():
        raise ApiError("forbidden", "This key looks and never writes")
    log.info("viewer_read route=%s", template)


def check_builder_read(request: Request, principal_id: str, *, reader: bool = False) -> None:
    """Refuse (403) what is not a listed read, and (404, the body of a missing one) what is
    outside the member projects. `reader`: the table of a reader key (CL-313), which also leaves
    the member project's slug for the read log (`request.state.reader_project`)."""
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    table = reader_read_routes() if reader else {**builder_read_routes(), **builder_run_routes()}
    kind = table.get((request.method, template or ""))
    if kind is None:
        raise ApiError(
            "forbidden",
            "This key reads tickets, comments and rules only"
            if reader
            else "This key reads tickets, comments and attachments only",
        )
    if kind == "self":  # the caller's own principal: no project is read
        log.info(
            "%s_read label=%s route=%s",
            "reader" if reader else "builder",
            label_of(request),
            template,
        )
        return
    db = request.app.state.chl.db
    members = member_projects(db, principal_id)  # ONE snapshot of the request, as before CL-675
    who = _Limited(principal_id, builder_reader=not reader, reader=reader)

    def outside(project: str) -> bool:
        """CL-675: the ONE membership rule (`sees_project`), at each of the six places below,
        decided against the request's one snapshot."""
        return not sees_project(db, who, project, members=members)

    if kind == "project-query":
        wanted = request.query_params.getlist("project")
        if len(wanted) != 1:
            raise ApiError("validation_error", "A project is required", {"field": "project"})
        project = _project_by_slug(request, wanted[0])
        if project is None or outside(project):
            raise ApiError("not_found", "Project not found")
        for ref in request.query_params.getlist("parent"):  # no probing of other projects
            found = _ticket_project(request, ref)
            if found is None or outside(found):
                raise ApiError("not_found", "Ticket not found")
    elif kind == "project-slug":
        project = _project_by_slug(request, str(request.path_params.get("slug", "")))
        if project is None or outside(project):
            raise ApiError("not_found", "Project not found")
    elif kind == "ticket":
        project = _ticket_project(request, str(request.path_params.get("ref", "")))
        if project is None or outside(project):
            raise ApiError("not_found", "Ticket not found")
    elif kind == "run":
        run = request.app.state.chl.db.query_one(
            "SELECT project_id FROM scheduled_task_runs WHERE id = ?",
            (str(request.path_params.get("run_id", "")),),
        )
        project = None if run is None else str(run["project_id"])
        if project is None or outside(project):
            raise ApiError("not_found", "Scheduled run not found")
    else:
        project = _attachment_project(request, str(request.path_params.get("attachment_id", "")))
        if project is None or outside(project):
            raise ApiError("not_found", "Attachment not found")
    if reader:
        request.state.reader_project = _slug_of(request, project)
    log.info(
        "%s_read label=%s route=%s", "reader" if reader else "builder", label_of(request), template
    )
