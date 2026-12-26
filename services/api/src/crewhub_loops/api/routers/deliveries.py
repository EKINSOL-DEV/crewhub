"""Router `deliveries`: postman endpoints, requeue, `seen`, coordinator notifications (PLAN §2, §5).

Claim, state and notification endpoints are role `router` only; listing is `router` or an operator;
requeue is operators; `seen` is any agent (the domain checks it is the recipient). The state
machine lives in `domain/deliveries.py`; a handler only maps HTTP to it. Every endpoint first runs
the lease sweep (`claimed`, started, lease expired -> `uncertain`), so a crashed CLI is settled by
the next request of anyone who asks, without a background task.
"""

import logging
from collections import Counter
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi import Response as HttpResponse

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import delivery_out
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth import still
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_agent,
    require_agent_role,
    require_operator,
)
from crewhub_loops.contracts.common import DeliveryReason, DeliveryState, Response
from crewhub_loops.contracts.deliveries import (
    ApartRecipient,
    AttemptRequest,
    ClaimResponse,
    DeliveriesResponse,
    DeliveryOut,
    DeliveryRoute,
    DmDueResponse,
    HaveReadRequest,
    HaveReadResponse,
    LaneDueResponse,
    LateRecipient,
    LateResponse,
    NoticeResponse,
    NotificationOut,
    NotificationSentRequest,
    RetryLaterRequest,
    RetryLaterResponse,
    SettleRequest,
    SettleResponse,
    UncertainRequest,
    UnroutableRequest,
)
from crewhub_loops.domain import deliveries as delivery_service
from crewhub_loops.domain import (
    delivery_wait,
    lane_health,
    late_deliveries,
    notification_lines,
    plugin_answers,
)
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.timeutil import utcnow

logger = logging.getLogger(__name__)

MOUNT_ORDER = 510  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "system_role": [
        ("POST", "/api/deliveries/claim"),
        ("POST", "/api/deliveries/settle"),
        ("POST", "/api/deliveries/{delivery_id}/forwarded"),
        ("POST", "/api/deliveries/{delivery_id}/requeue"),
        ("POST", "/api/deliveries/{delivery_id}/retry-later"),
        ("POST", "/api/deliveries/{delivery_id}/started"),
        ("POST", "/api/deliveries/{delivery_id}/uncertain"),
        ("POST", "/api/deliveries/{delivery_id}/unroutable"),
        ("POST", "/api/notifications/{notification_id}/claim"),
        ("POST", "/api/notifications/{notification_id}/sent"),
    ],
    "own_object": [
        ("POST", "/api/deliveries/have-read"),
        ("POST", "/api/deliveries/{delivery_id}/seen"),
    ],
}
logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

RouterDep = Annotated[Principal, Depends(require_agent_role("router"))]
OperatorDep = Annotated[Principal, Depends(require_operator)]
AgentDep = Annotated[Principal, Depends(require_agent)]
NO_CONTENT = HttpResponse(status_code=204)


class NotificationDetail(NotificationOut):
    """A notification plus what the CLI needs for its one line, without further calls."""

    dm_message_id: str | None = None
    ticket_key: str | None = None  # null only for a delivery-less row (`kinds=all`)
    state: DeliveryState | None = None
    last_error: str | None = None
    delivery_reason: str | None = None  # `stalled` for a watchdog nudge's own delivery alert
    line: str | None = None  # the finished line of a watchdog row (ids, numbers, UTC only)
    recipient_session: str | None = None  # the recipient agent row's herdr session


class NotificationClaim(Response):
    claim_id: str
    # WHO the notice is for now: a notice for the coordinator is resolved at the claim, so a
    # hand-over between the listing and the claim changes it; the drain types to THIS recipient
    recipient_id: str | None = None
    recipient_session: str | None = None
    # a Planned notice (CL-102) is checked again at the claim and its line built there, from what is
    # still true: the drain types this one, not the one it listed earlier
    line: str | None = None


class NotificationSent(NotificationSentRequest):
    claim_id: str


class NotificationDetails(Response):
    """`{"notifications": [...]}`; camelCase like every response."""

    notifications: list[NotificationDetail]


def _sweep(state: AppState) -> None:
    cfg = WatchdogConfig.from_settings(state.settings)
    with still.tidying():
        delivery_service.sweep(state.db, state.bus, watchdog_cfg=cfg)


def _reader_or_operator(principal: PrincipalDep) -> Principal:
    if principal.kind == "agent" and principal.agent_role == "router":
        return principal
    if principal.is_operator:
        return principal
    raise ApiError("forbidden", "Router or operator only")


ReaderDep = Annotated[Principal, Depends(_reader_or_operator)]


@router.get("/deliveries")
def list_deliveries(
    principal: ReaderDep,
    state: StateDep,
    state_filter: Annotated[DeliveryState | None, Query(alias="state")] = None,
    due: Annotated[int, Query(ge=0, le=1)] = 0,
    limit: Annotated[int, Query(ge=1, le=20)] = 20,
    reason: Annotated[DeliveryReason | None, Query()] = None,
    newest: Annotated[int, Query(ge=0, le=1)] = 0,
) -> DeliveriesResponse:
    _sweep(state)
    rows = delivery_service.list_deliveries(
        state.db,
        state=state_filter,
        due=bool(due),
        limit=limit,
        viewer_id=principal.id,
        reason=reason,
        newest_first=bool(newest),
    )
    return DeliveriesResponse(deliveries=[delivery_out(r) for r in rows])


@router.get("/deliveries/dm-due", response_model=DmDueResponse)
def dm_due(_: RouterDep, state: StateDep) -> DmDueResponse:
    """Is a DM claimable now? One boolean: no id, no count, no timestamp. The event stream does not
    carry chat events to the postman, so its watcher asks this instead. RouterDep like the claim: it
    reveals less than the claim already does to the same principals."""
    state.watcher_asked_at = utcnow()  # CL-928: the watcher lives
    _sweep(state)
    return DmDueResponse(dm_due=delivery_service.dm_due(state.db))


@router.get("/deliveries/late")
def late(principal: OperatorDep, state: StateDep) -> LateResponse:
    """CL-928: who has waited longer than 30 minutes, and since when the watcher itself is
    silent, for the notice above every page of an admin. A
    read: it needs no watcher and no postman, and it types nothing. An operator agent gets no chat:
    not in the count, and no name that has only chat waiting."""
    now, asked = utcnow(), state.watcher_asked_at
    cfg = WatchdogConfig.from_settings(state.settings)
    found = late_deliveries.page(state.db, now, asked, chat=principal.is_admin, cfg=cfg)
    return LateResponse(
        late=[
            LateRecipient(**{k: v for k, v in one.items() if k != "chat"}) for one in found["late"]
        ],
        apart=[
            ApartRecipient(**{k: v for k, v in one.items() if k != "chat"})
            for one in found["apart"]
        ],
        coordinator=found["coordinator"],
        watcher_silent_since=late_deliveries.silent_since(state.db, now, asked),
    )


@router.get("/deliveries/lane-due", response_model=LaneDueResponse)
def lane_due(principal: RouterDep, state: StateDep) -> LaneDueResponse:
    """Is a lane wake claimable now: one boolean. Router key only (the postman's), like `dm-due`.
    A read: it settles and moves nothing (the claim does that)."""
    return LaneDueResponse(lane_due=delivery_service.lane_due(state.db))


@router.get("/deliveries/{delivery_id}")
def delivery_detail(delivery_id: str, principal: ReaderDep, state: StateDep) -> DeliveryOut:
    row = delivery_service.get_delivery(state.db, delivery_id, viewer_id=principal.id)
    return delivery_out(row)


@router.post("/deliveries/claim", response_model=ClaimResponse)
def claim(
    principal: RouterDep,
    state: StateDep,
    reason: Annotated[DeliveryReason | None, Query()] = None,
) -> ClaimResponse | HttpResponse:
    # RouterDep, as for the plain claim: `reason` only narrows what the same principals may already
    # claim, it grants nothing more (a test pins the principal set to the plain claim's).
    _sweep(state)
    got = delivery_service.claim(
        state.db,
        state.bus,
        public_url=state.public_url(),
        actor_id=principal.id,
        watchdog_cfg=WatchdogConfig.from_settings(state.settings),
        reason=reason,
    )
    if got is None:
        return NO_CONTENT
    route = got["route"]
    assert isinstance(route, dict)
    return ClaimResponse(
        delivery=delivery_out(got["delivery"]),  # type: ignore[arg-type]
        attempt_id=str(got["attempt_id"]),
        lease_until=str(got["lease_until"]),
        route=DeliveryRoute(**route),
    )


@router.post("/deliveries/{delivery_id}/started", status_code=204)
def started(delivery_id: str, body: AttemptRequest, _: RouterDep, state: StateDep) -> HttpResponse:
    delivery_service.started(
        state.db,
        state.bus,
        delivery_id,
        body.attempt_id,
        watchdog_cfg=WatchdogConfig.from_settings(state.settings),
    )
    return NO_CONTENT


@router.post("/deliveries/{delivery_id}/forwarded", status_code=204)
def forwarded(
    delivery_id: str, body: AttemptRequest, principal: RouterDep, state: StateDep
) -> HttpResponse:
    delivery_service.forwarded(state.db, state.bus, delivery_id, body.attempt_id, principal.id)
    return NO_CONTENT


@router.post("/deliveries/{delivery_id}/retry-later")
def retry_later(
    delivery_id: str, body: RetryLaterRequest, principal: RouterDep, state: StateDep
) -> RetryLaterResponse:
    new_state, notify = delivery_service.retry_later(
        state.db, state.bus, delivery_id, body.attempt_id, body.code, principal.id
    )
    return RetryLaterResponse(state=new_state, notified=notify, notify_gman=notify)  # type: ignore[arg-type]


@router.post("/deliveries/{delivery_id}/uncertain")
def uncertain(
    delivery_id: str, body: UncertainRequest, principal: RouterDep, state: StateDep
) -> NoticeResponse:
    notify = delivery_service.uncertain(
        state.db, state.bus, delivery_id, body.attempt_id, body.code, principal.id
    )
    return NoticeResponse(state="uncertain", notified=notify, notify_gman=notify)


@router.post("/deliveries/{delivery_id}/unroutable")
def unroutable(
    delivery_id: str, body: UnroutableRequest, principal: RouterDep, state: StateDep
) -> NoticeResponse:
    new_state, notify = delivery_service.unroutable(
        state.db,
        state.bus,
        delivery_id,
        body.attempt_id,
        body.code,
        principal.id,
        watchdog_cfg=WatchdogConfig.from_settings(state.settings),
    )
    return NoticeResponse(state=new_state, notified=notify, notify_gman=notify)  # type: ignore[arg-type]


@router.post("/deliveries/{delivery_id}/requeue", status_code=204)
def requeue(delivery_id: str, principal: OperatorDep, state: StateDep) -> HttpResponse:
    delivery_service.requeue(state.db, state.bus, delivery_id, principal.id)
    return NO_CONTENT


@router.post("/deliveries/settle")
def settle(body: SettleRequest, principal: OperatorDep, state: StateDep) -> SettleResponse:
    if body.confirm is None:
        with state.db.reading() as reader:
            found = delivery_service.find_settlement(reader, body.recipient_id, body.before)
    else:
        found = delivery_service.settle_comment_notices(
            state.db,
            state.bus,
            body.recipient_id,
            body.before,
            body.confirm.count,
            body.confirm.code,
            principal.id,
        )
    return SettleResponse(
        count=len(found.chosen),
        code=found.code,
        limit=delivery_service.SETTLE_LIMIT,
        settled=body.confirm is not None,
        left=found.left,
        old_names=found.old_names,
    )


@router.post("/deliveries/have-read")
def have_read(body: HaveReadRequest, principal: AgentDep, state: StateDep) -> HaveReadResponse:
    """The caller's own notices only: whose they are comes from its key."""
    try:
        read = (str(ticket_service.get_ticket(state.db, body.ticket)["id"]), body.through)
    except ApiError as exc:  # the same words as for the comment: the answer tells nobody which
        raise ApiError("not_found", "No such ticket, or no such comment on it") from exc
    who, sure = principal.id, body.confirm
    if sure is None:
        with state.db.reading() as reader:
            found = delivery_service.find_settlement(reader, who, utcnow(), read)
    else:
        found = delivery_service.settle_comment_notices(
            state.db, state.bus, who, utcnow(), sure.count, sure.code, who, read
        )
    return HaveReadResponse(
        count=len(found.chosen),
        kinds=Counter(str(row["reason"]) for row in found.chosen),
        code=found.code,
        limit=delivery_service.SETTLE_LIMIT,
        settled=sure is not None,
        left=found.left,
        old_names=found.old_names,
    )


@router.post("/deliveries/{delivery_id}/seen", status_code=204)
def seen(delivery_id: str, principal: AgentDep, state: StateDep) -> HttpResponse:
    delivery_service.mark_seen(state.db, delivery_id, principal.id, state.bus)
    return NO_CONTENT


def _lane_watch_notice(state: AppState) -> None:
    """Each drain read checks the watcher (independent of the watchdog thread): one coordinator
    notice per outage, one on recovery. Never fails the read."""
    try:
        lane_health.check(state.db, utcnow(), owner_user_id=state.settings.owner_user_id)
    except Exception:  # noqa: BLE001 - informational
        return


def _late_notice(state: AppState) -> None:
    """CL-925: each drain read forgets a hold that is over and looks at what waits too long. Never
    fails the read."""
    try:
        now, cfg = utcnow(), WatchdogConfig.from_settings(state.settings)
        delivery_wait.check(state.db, now)
        late_deliveries.check(state.db, now, cfg)
    except Exception:  # noqa: BLE001 - informational
        logger.warning("the check of late deliveries failed", exc_info=True)


@router.get("/notifications")
def list_notifications(
    _: RouterDep,
    state: StateDep,
    due: Annotated[int, Query(ge=0, le=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    kinds: Annotated[Literal["deliveries", "all"], Query()] = "deliveries",
) -> NotificationDetails:
    _sweep(state)
    _lane_watch_notice(state)
    _late_notice(state)
    now, page = utcnow(), plugin_answers.Page(state.db)
    rows: list[tuple[dict[str, Any], str | None]] = []
    last: dict[str, tuple[dict[str, Any], str | None]] = {}  # by recipient, one each
    # Who asks for all of them (`due` off) is no sender: nothing is left out, so it reads no more.
    for r in delivery_service.list_notifications(
        state.db, due=bool(due), limit=None if due else limit, kinds=kinds
    ):
        if len(rows) == limit:
            break
        waited = bool(due) and delivery_service.goes_last(r, now)
        if waited and r["recipient_id"] in last:
            continue
        # A notice whose words are not there yet is not in the list: the sender closes a notice
        # without a line, and this one is still due. It never hides what comes behind it.
        try:
            line = notification_lines.line_for(page, r, now)
        except plugin_answers.NotYetError:
            if due:
                continue
            line = None
        if waited and line is not None:
            last[r["recipient_id"]] = (r, line)
        else:
            rows.append((r, line))
    return NotificationDetails(
        notifications=[
            NotificationDetail(
                id=r["id"],
                delivery_id=r["delivery_id"],
                recipient_id=r["recipient_id"],
                code=r["code"],
                created_at=r["created_at"],
                ticket_key=r["ticket_key"],
                delivery_recipient_id=r["delivery_recipient_id"],
                subject=r["subject"],
                state=r["state"],
                last_error=r["last_error"],
                delivery_reason=r["delivery_reason"],
                dm_message_id=r["dm_message_id"],
                line=line,
                recipient_session=notification_lines.recipient_session(state.db, r["recipient_id"]),
            )
            for r, line in [*rows, *last.values()][:limit]
        ]
    )


@router.post("/notifications/{notification_id}/claim")
def notification_claim(notification_id: str, _: RouterDep, state: StateDep) -> NotificationClaim:
    """Exclusive right to prompt the coordinator for this notification (409 for every other
    drain)."""
    _sweep(state)
    page, line = plugin_answers.Page(state.db), None
    asks = plugin_answers.decides(plugin_answers.NUDGES) and notification_lines.plugins_words(
        page, notification_id
    )
    if asks:  # before the claim: once claimed, a notice without a line is closed
        try:
            line = notification_lines.claimed_line(page, notification_id, utcnow())
        except plugin_answers.NotYetError:
            raise ApiError("conflict", "The nudge has no text now") from None
    claim_id = delivery_service.claim_notification(
        state.db, notification_id, WatchdogConfig.from_settings(state.settings)
    )
    claimed = state.db.query_one(
        "SELECT recipient_id FROM notifications WHERE id = ?", (notification_id,)
    )
    recipient = None if claimed is None else str(claimed["recipient_id"])
    return NotificationClaim(
        claim_id=claim_id,
        recipient_id=recipient,
        recipient_session=(
            None if recipient is None else notification_lines.recipient_session(state.db, recipient)
        ),
        line=line if asks else notification_lines.claimed_line(state.db, notification_id, utcnow()),
    )


@router.post("/notifications/{notification_id}/sent", status_code=204)
def notification_sent(
    notification_id: str, body: NotificationSent, _: RouterDep, state: StateDep
) -> HttpResponse:
    delivery_service.mark_notification_sent(state.db, notification_id, body.outcome, body.claim_id)
    return NO_CONTENT
