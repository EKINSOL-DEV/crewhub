"""Deliveries, the agent queue and coordinator notifications (PLAN §2, §5)."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from crewhub_loops.contracts.common import (
    DeliveryReason,
    DeliveryState,
    PrincipalId,
    Request,
    Response,
)
from crewhub_loops.contracts.tickets import TicketSummary


class DeliveryOut(Response):
    id: str
    event_seq: int
    recipient_id: str
    ticket_id: str | None
    dm_message_id: str | None = None
    lane_alert_id: str | None = None
    report_id: str | None = None  # CL-498: the report a `report_comment` delivery is about
    report_comment_id: str | None = None
    scheduled_run_id: str | None = None  # CL-497: the run a `scheduled` delivery is about
    comment_id: str | None = None
    reason: DeliveryReason
    state: DeliveryState
    attempts: int
    attempt_id: str | None = None
    attempted_session: str | None = None
    lease_until: str | None = None
    next_attempt_at: str | None = None
    last_error: str | None = None
    seen_at: str | None = None
    created_at: str
    updated_at: str


class DeliveriesResponse(Response):
    deliveries: list[DeliveryOut]


class QueueResponse(Response):
    deliveries: list[DeliveryOut]
    tickets: list[TicketSummary]


class DeliveryRoute(Response):
    session: str
    agent: str
    message: str  # server-built, control chars stripped, <= 100 chars of title


class ClaimResponse(Response):
    delivery: DeliveryOut
    attempt_id: str
    lease_until: str
    route: DeliveryRoute


class DmDueResponse(Response):
    dm_due: bool


class AttemptRequest(Request):
    attempt_id: str


class RetryLaterRequest(Request):
    attempt_id: str
    code: Literal[
        "agent_blocked", "session_down", "input_obstructed", "lead_busy", "recipient_busy"
    ]


class LaneDueResponse(Response):
    lane_due: bool


class RetryLaterResponse(Response):
    state: DeliveryState
    # True when this report wrote a NEW notice (to the coordinator; for a DM, to its author)
    notified: bool
    # @deprecated the old name of `notified`, with the same value; it goes after release 2
    # (CL-491.2 PR-2a')
    notify_gman: bool


class SettleRequest(Request):
    """CL-925. Without `expect` the answer only counts. `before` and `expect` go together: exactly
    this moment and exactly this count, or nothing is settled."""

    recipient_id: PrincipalId
    before: AwareDatetime
    expect: Annotated[int, Field(ge=1)] | None = None


class SettleResponse(Response):
    count: int  # the ordinary comments and mentions of this agent that waited since before `before`
    settled: bool  # False: counted only, nothing changed
    left: dict[str, int]  # the ticket notices that stay, per kind; they are still delivered


class UncertainRequest(Request):
    attempt_id: str
    code: Literal["timeout", "prompt_stalled", "crashed", "unsent_line"]


class UnroutableRequest(Request):
    attempt_id: str
    code: Literal["agent_missing"]


class NoticeResponse(Response):
    # True when this report wrote a NEW notice (to the coordinator; for a DM, to its author)
    notified: bool
    # @deprecated the old name of `notified`, with the same value; it goes after release 2
    # (CL-491.2 PR-2a')
    notify_gman: bool


# CL-491.2 PR-2a: the old class name, for one release; it goes with `notify_gman` (PR-2a')
NotifyGmanResponse = NoticeResponse


class NotificationOut(Response):
    """`recipient_id` is the coordinator's principal, always. `delivery_recipient_id`, `ticket_key`
    and `subject` stay empty until the watchdog API fills them; a watchdog row can have no
    delivery."""

    id: str
    delivery_id: str | None
    recipient_id: str
    code: str
    created_at: str
    delivery_recipient_id: str | None = None
    ticket_key: str | None = None
    subject: str | None = None


class NotificationsResponse(Response):
    notifications: list[NotificationOut]


class NotificationSentRequest(Request):
    outcome: Literal["sent", "uncertain"]
