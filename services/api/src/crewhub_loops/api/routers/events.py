"""Router `events` (PLAN §2, §3): the event list and the NDJSON stream."""

from typing import Annotated, Any, Literal

import anyio.to_thread
from fastapi import APIRouter, Depends, Header, Query, Request

from crewhub_loops.api.cursor import CursorBox, derive_key, expired
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import get_state
from crewhub_loops.api.stream import (
    BoundedStream,
    EventFilter,
    StreamLimiter,
    current_tail,
    fetch_events,
    stream_events,
    visible_tail,
)
from crewhub_loops.auth.deps import (
    RESTRICTED_REFUSAL,
    Principal,
    current_principal,
    require_user,
    resolve_principal,
)
from crewhub_loops.auth.device import load_or_create_key
from crewhub_loops.contracts.events import EVENT_TYPES
from crewhub_loops.domain.project_access import is_restricted
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.settings import Settings

MOUNT_ORDER = 470  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/events"),
        ("GET", "/api/events/stream"),
    ],
}
router = APIRouter(prefix="/api")

STREAM_HEADERS = {"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"}


def _filter(
    principal: Principal,
    project: str | None,
    types: list[str],
    for_: Literal["me"] | None,
    notify: bool = False,
    ticket_id: str | None = None,
    own: bool = False,
    settings: Settings | None = None,
) -> EventFilter:
    names = tuple(
        dict.fromkeys(n.strip() for value in types for n in value.split(",") if n.strip())
    )
    unknown = [n for n in names if n not in EVENT_TYPES]
    if unknown:
        raise ApiError("validation_error", "Unknown event type", {"types": unknown})
    if notify and principal.kind != "user":
        raise ApiError("forbidden", "Notifications are for people", status=403)
    return EventFilter(
        viewer_id=principal.id,
        # through the world's origin the maker is the signed-in person; for a viewer key, its maker
        maker_id=principal.id if own else (principal.viewer_maker if principal.viewer else None),
        own_chat=own,
        ticket_id=ticket_id,
        project=project,
        types=names,
        for_me=principal.id if for_ == "me" else None,
        notify_for=principal.id if notify else None,
        owner_settings=settings if notify else None,  # CL-772: only a notify stream asks it
        # the admin check is live in SQL; only the operator AGENTS need the flag (set at open)
        operator=principal.kind == "agent" and principal.is_operator,
    )


AfterQuery = Annotated[int | None, Query(ge=0, le=2**62)]
ProjectQuery = Annotated[str | None, Query(max_length=64)]
# a ticket ref (the global id or the display key), as the ticket routes take it: only that
# ticket's events; one that names no ticket is the ticket routes' 404
TicketQuery = Annotated[str | None, Query(max_length=64)]
TypesQuery = Annotated[list[str], Query(max_length=64)]
ForQuery = Annotated[Literal["me"] | None, Query(alias="for")]
NotifyQuery = Annotated[bool, Query()]
FromQuery = Annotated[Literal["tail"] | None, Query(alias="from")]
CursorQuery = Annotated[str | None, Query(max_length=512)]  # judged in code: a 410, not a 400
# an integer (what a client stored from a line) or, since CL-406, a sealed cursor token
LastEventId = Annotated[str | None, Header(alias="Last-Event-ID", max_length=512)]
AFTER_MAX = 2**62


def cursor_box(request: Request) -> CursorBox:
    """The box of sealed cursors (CL-406): its key is a labelled HMAC of `device-cookie.key`,
    made once per process."""
    state = get_state(request)
    box = state.services.get("events_cursor")
    if box is None:
        box = state.services.setdefault(
            "events_cursor", CursorBox(derive_key(load_or_create_key(state.settings.state_dir)))
        )
    return box  # type: ignore[no-any-return]


def open_cursor(box: CursorBox, token: str, flt: EventFilter, db: Any) -> tuple[int, int]:
    """`(S, W)` of a token for THIS caller and filter, else the one 410. A `W` above the log's
    tail means the log is shorter than when the token was made (a restored backup).

    ONE road for every case (the outside review on #818: timing): the tail is ALWAYS read first,
    then the token is opened, and a token that does not open gets a `W` above any tail, so a forged,
    foreign, old-key, damaged and too-new token all run the same steps and end in the same 410."""
    tail = current_tail(db)
    try:
        seen, checked = box.open(token, flt)
    except ApiError:
        seen, checked = 0, tail + 1  # the dummy W: the same comparison, the same answer
    if checked > tail:
        raise expired()
    return seen, checked


def resolve_resume(
    after: int | None, cursor: str | None, last_event_id: str | None
) -> tuple[int | None, str | None]:
    """`(after, cursor token)`; at most one is set. Only a request that is itself malformed is a
    400: `cursor` and `after` together. The `after` query wins over a header (CL-403). A
    `Last-Event-ID` that is a non-negative integer is `after`; ANY other value is judged as a sealed
    cursor by `open_cursor` and is the one 410 `cursor_expired` when it does not open (a truncated
    token is not told apart from a forged one, and never silently starts a live stream)."""
    if cursor is not None:
        if after is not None:
            raise ApiError(
                "validation_error", "Send either cursor or after, not both", {"field": "cursor"}
            )
        return None, cursor
    if after is not None or last_event_id is None:
        return after, None
    text = last_event_id.strip()
    if text.isascii() and text.isdigit() and int(text) <= AFTER_MAX:
        return int(text), None
    return None, text


def _own(request: Request) -> bool:
    """Through CrewHub World's own origin (set by the origin guard, never by the caller)."""
    return bool(getattr(getattr(request, "state", None), "world_origin", False))


async def _ticket_id(db: Any, ref: str | None) -> str | None:
    """The id of the ticket `ticket=` names (404 as the ticket routes), before any slot is taken."""
    if ref is None:
        return None
    return str((await anyio.to_thread.run_sync(get_ticket, db, ref))["id"])


@router.get("/events")
async def list_events(
    request: Request,
    principal: Annotated[Principal, Depends(require_user)],
    after: AfterQuery = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
    project: ProjectQuery = None,
    ticket: TicketQuery = None,
    types: TypesQuery = [],  # noqa: B006 - read only
    for_: ForQuery = None,
    notify: NotifyQuery = False,
    from_: FromQuery = None,
    cursor: CursorQuery = None,
) -> dict[str, Any]:
    """`lastSeq` is the seq to pass as the next `after`: the seq of the last row returned, else
    the `after` sent. It never passes an event the caller may not see (CL-390): the log's tail
    would show that hidden activity happened. Rows the filter dropped are scanned again next
    time, never skipped."""
    state = get_state(request)
    db = state.db
    flt = _filter(
        principal,
        project,
        types,
        for_,
        notify,
        await _ticket_id(db, ticket),
        _own(request),
        state.settings,  # CL-772: the live settings; the owner id is read at each batch
    )
    box = cursor_box(request)
    _, token = resolve_resume(after, cursor, None)
    start, checked = after or 0, None
    if token is not None:  # CL-406: resume at W (everything up to it is judged), report from S
        start, checked = await anyio.to_thread.run_sync(open_cursor, box, token, flt, db)
    tail = await anyio.to_thread.run_sync(current_tail, db)  # read BEFORE the query: see below
    if from_ == "tail":  # CL-390: no events; the cursor of "now" for THIS caller
        seen = await anyio.to_thread.run_sync(lambda: visible_tail(db, flt, fallback=False))
        return {"events": [], "lastSeq": seen, "cursor": box.seal(flt, seen, max(tail, seen))}
    scan = start if checked is None else checked
    events, last = await anyio.to_thread.run_sync(
        lambda: fetch_events(db, after=scan, limit=limit, flt=flt)
    )
    seen = start if not events else last  # S: the last returned, else where the caller was
    # W: a full page proves nothing past its last row; a short one judged everything up to the tail
    # read before the query (anything committed since is above it and is found next time)
    full = len(events) >= limit
    judged = last if full else max(tail, last, scan)
    return {"events": events, "lastSeq": seen, "cursor": box.seal(flt, seen, judged)}


@router.get("/events/stream")
async def event_stream(
    request: Request,
    principal: Annotated[Principal, Depends(require_user)],
    after: AfterQuery = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 500,  # accepted for parity, batches are fixed
    project: ProjectQuery = None,
    ticket: TicketQuery = None,
    types: TypesQuery = [],  # noqa: B006 - read only
    for_: ForQuery = None,
    notify: NotifyQuery = False,
    last_event_id: LastEventId = None,
    cursor: CursorQuery = None,
) -> BoundedStream:
    """NDJSON; without `after` or a `Last-Event-ID` header the stream starts at the newest event
    this caller may see (live only)."""
    state = get_state(request)
    flt = _filter(
        principal,
        project,
        types,
        for_,
        notify,
        await _ticket_id(state.db, ticket),
        _own(request),
        state.settings,  # CL-772: the live settings; the owner id is read at each batch
    )
    # before the slot is taken: a bad header or a cursor that cannot be used costs none
    resume, token = resolve_resume(after, cursor, last_event_id)
    box = cursor_box(request)
    scan_from: int | None = None
    if token is not None:  # CL-406: S is the public position, W where the scanning starts
        resume, scan_from = await anyio.to_thread.run_sync(open_cursor, box, token, flt, state.db)
    limiter = state.services.setdefault("streams", StreamLimiter())
    if not limiter.acquire(principal.id):
        raise ApiError(
            "too_many_streams",
            "Too many open event streams",
            status=429,
            headers={"Retry-After": "5"},
        )
    try:  # the slot is reserved BEFORE the seed query runs, and given back when anything fails
        # CL-853 S3: the kick generation is taken before the seed reads: a marking that commits
        # from here on kicks a newer generation and ends the stream; one that committed earlier
        # (also during the cursor read above) is seen by the restriction read just before the
        # stream is admitted (below)
        opened = limiter.generation(principal.id)
        if resume is not None:
            start = resume
        else:  # live: S = the newest event the caller may see (0 if none in the look-back, never a
            # rounded edge), W = the real tail, which only the sealed cursor carries
            tail = await anyio.to_thread.run_sync(current_tail, state.db)
            start = await anyio.to_thread.run_sync(
                lambda: visible_tail(state.db, flt, fallback=False)
            )
            scan_from = max(tail, start)

        def revalidate() -> None:
            """Same resolution as the request had; raises `ApiError` when the caller is no longer
            valid (revoked key, expired session, disabled account) or now resolves to someone
            else."""
            current = resolve_principal(request)
            if current.id != principal.id or current.kind != principal.kind:
                raise ApiError("unauthenticated", "Authentication changed")
            if current.is_operator != principal.is_operator:
                # the filter was built from the old flag: close, the client reconnects with the new
                raise ApiError("unauthenticated", "Authentication changed")
            if current.restricted != principal.restricted:
                # CL-853 S3: the second lock behind the marking's kick (a restricted person
                # reaches no stream: the boundary refuses the reconnect)
                raise ApiError("unauthenticated", "Authentication changed")

        # Test seam (see AuthGuard): with `current_principal` overridden there are no credentials
        # to look at, so there is nothing to revalidate.
        overridden = current_principal in request.app.dependency_overrides
        if principal.kind == "user" and await anyio.to_thread.run_sync(
            is_restricted, state.db, principal.id
        ):  # CL-853 S3: marked while the stream was being set up (the boundary's own refusal)
            raise ApiError("forbidden", RESTRICTED_REFUSAL, status=403)
        return BoundedStream(
            stream_events(
                state.db,
                state.bus,
                after=start,
                flt=flt,
                revalidate=None if overridden else revalidate,
                scan_from=scan_from,
                box=box,
                ended=lambda: limiter.generation(principal.id) != opened,
            ),
            media_type="application/x-ndjson",
            headers=STREAM_HEADERS,
            on_close=lambda: limiter.release(principal.id),
        )
    except BaseException:  # the response is built inside the cleanup too: no slot is ever leaked
        limiter.release(principal.id)
        raise
