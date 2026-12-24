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
    since: dict[str, str] = {}  # with `line`: per ticket id, when its oldest comment was written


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


class LateRecipient(Response):
    """CL-925: what is due for one agent for longer than 30 minutes."""

    agent: str
    count: int
    since: str  # since when the oldest of them waits
    delivered: str | None  # when a ticket notice last reached this agent; null: never
    # what the last look found: text in its input field, an open question, no answer, no lane
    in_the_way: Literal["input", "question", "unreachable", "missing"] | None
    # the watcher does not ask for work any more; or it asks, and yet they stay: with a postman
    # lane, or without one (the watcher delivers by itself)
    why: Literal["watcher_silent", "not_picked_up", "not_arriving"]


class ApartRecipient(Response):
    """What waits as long, and stands still on purpose."""

    agent: str
    count: int
    since: str
    # the agent is switched off; all delivery is paused while an agent gets a new name
    why: Literal["off", "paused"]


class LateResponse(Response):
    late: list[LateRecipient]  # the longest wait first
    apart: list[ApartRecipient]
    # did the last line to the coordinator arrive; "nobody": no agent holds that role
    coordinator: Literal["told", "not_told", "nobody"]
    # the watcher has not asked for work since then (15 minutes or more), also when nothing waits
    watcher_silent_since: str | None


class LaneDueResponse(Response):
    lane_due: bool


class RetryLaterResponse(Response):
    state: DeliveryState
    # True when this report wrote a NEW notice (to the coordinator; for a DM, to its author)
    notified: bool
    # @deprecated the old name of `notified`, with the same value; it goes after release 2
    # (CL-491.2 PR-2a')
    notify_gman: bool


class SettleConfirm(Request):
    """What the count said. Another count, other notices or a changed one: 409."""

    count: Annotated[int, Field(ge=1)]
    code: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]


class SettleRequest(Request):
    """CL-925. Without `confirm` the answer only counts. `before` and `confirm` go together: exactly
    this moment, this count and these notices, or nothing is settled."""

    recipient_id: PrincipalId
    before: AwareDatetime
    confirm: SettleConfirm | None = None


class SettleResponse(Response):
    count: int  # the ordinary comments and mentions of this agent that waited since before `before`
    code: str  # stands for the agent, the moment and exactly these notices: for `confirm`
    limit: int  # the most that one confirmation settles
    settled: bool  # False: counted only, nothing changed
    left: dict[str, int]  # ticket notices that stay in the queue, per kind
    old_names: dict[str, int]  # ticket notices that wait under an old name of this agent; they stay


class HaveReadRequest(Request):
    """CL-925: the caller has read this ticket up to and including one comment. No field for a name:
    it is the agent whose key asks. `confirm` as for settling."""

    ticket: str  # its key or id
    through: str  # the id of the comment
    confirm: SettleConfirm | None = None


class HaveReadResponse(SettleResponse):
    kinds: dict[str, int]  # the counted notices per kind


class UncertainRequest(Request):
    attempt_id: str
    code: Literal["timeout", "prompt_stalled", "crashed", "unsent_line"]


class UnroutableRequest(Request):
    attempt_id: str
    code: Literal["agent_missing", "route_refused"]


class NoticeResponse(Response):
    # after this report; CL-925: `unroutable` answers `pending` while it waits for the lane
    state: DeliveryState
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
