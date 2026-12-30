"""Event envelope (PLAN §3), activity, events and per-event payload shapes.

Payloads never carry credentials or bodies.
"""

from typing import Any, Literal, get_args

from pydantic import Field

from crewhub_loops.contracts.common import (
    ActorRef,
    DeliveryReason,
    DeliveryState,
    ProjectRef,
    Response,
    TicketRef,
)
from crewhub_loops.contracts.notifications import NotifyType
from crewhub_loops.contracts.plugins import LeftOutReason

EventType = Literal[
    "ticket.created",
    "ticket.updated",
    "ticket.moved",
    "comment.created",
    "comment.updated",
    "comment.deleted",
    "link.added",
    "link.updated",
    "link.removed",
    "attachment.added",
    "dm.created",
    "dm.answered",
    "delivery.created",
    "delivery.updated",
    "team.updated",
    "agent_action.ambiguous",
    "agent_action.expired",
    "agent-action.updated",
    "ticket.progress",
    "ticket.archived",
    "ticket.unarchived",
    "release.created",
    "release.updated",
    "release.published",
    "release.deleted",
    "deploy.updated",
    "ticket.stalled",
    "ticket.resumed",
    "project.created",
    "project.updated",
    "project.reordered",
    "project.archived",
    "project.restored",
    "label.created",
    "label.updated",
    "label.deleted",
    "repo.created",
    "repo.updated",
    "repo.retired",
    "repo.unretired",
    "milestone.created",
    "milestone.updated",
    "milestone.completed",
    "milestone.cancelled",
    "milestone.archived",
    "milestone.restored",
    "milestone.deleted",
    "milestone.tickets_attached",
    "milestone.tickets_detached",
    "milestone.handoff",
    "milestone.handoff_withdrawn",
    "lane.alert",
    "lane-watch.updated",
    "host.reported",
    "onboarding.updated",
    "owner-request.updated",  # CL-298: ids only, the owner alone
    # administration (CL-124): agents, rights, profiles, policies, features; admins only
    "agent.created",
    "agent.updated",
    "agent-membership.updated",
    "agent-right.granted",
    "agent-right.revoked",
    "lane.updated",
    "profile.updated",
    "policy.created",
    "feature.updated",
    "delegation.consumed",
    "automation.ran",  # CL-312 S4: one per automation run; never a trigger
    "ticket.quiet",  # CL-312 7a: a ticket stayed quiet; the automations' time trigger
    # CL-498: reports (ids only, never a title or a body); project events, no ticket
    "report.created",
    "report.updated",
    "report.deleted",
    "report.commented",
    "report.comment_updated",
    "report.comment_deleted",
    "report.archived",
    "report.restored",
    "scheduled.run",  # CL-497 S4: a scheduled run was started (ids only)
    # CL-853: project access (ids only); human admins only. Registered at S2, written from S3 on.
    "project-access.revised",
    "project-access.lead_triage",
    "project-access.definition_saved",
    "restriction.updated",
    "plugin.left_out",
    "intake.notice",  # CL-856: only the person it is for; the number and what happened, no text
    "thread.changed",  # CL-969: a thread was closed or opened again, or a text of it erased
    "thread.written",  # CL-969: a message in Threads, for who may read the thread; never a text
]

# CL-654: the one hand list is the `EventType` Literal above; this tuple is read from it
EVENT_TYPES: tuple[str, ...] = get_args(EventType)

# Written by the administration of agents and their rights (CL-124): visible to human admins only in
# `/api/events` and the stream, and not part of the activity feed. Ids only, never credentials.
ADMIN_EVENT_TYPES: tuple[str, ...] = (
    "agent.created",
    "agent.updated",
    "agent-membership.updated",
    "agent-right.granted",
    "agent-right.revoked",
    "lane.updated",
    "profile.updated",
    "policy.created",
    "feature.updated",
    "delegation.consumed",
    "project-access.revised",
    "project-access.lead_triage",
    "project-access.definition_saved",
    "restriction.updated",
    "plugin.left_out",
)


# CL-654: the rows of the dashboard activity feed, named: 25 of the 82 event types are
# activity. Everything else is plumbing or audit and lives on its own screen: deliveries, lane
# and host events, team and onboarding state, owner requests, project, label, repo and
# milestone administration, agent administration and project access (`ADMIN_EVENT_TYPES`),
# reports other than a report written or commented, automations, quiet and scheduled runs, and
# `ticket.progress` (a status line on the ticket's Progress tab).
# A NEW event type is NOT a feed row until somebody lists it here (it used to appear in
# everybody's feed until somebody added it to a deny list). Who may SEE a row is not decided
# here: that is the visibility rule (`api/stream.py`).
FEED_TYPES: frozenset[str] = frozenset(
    {
        "ticket.created",
        "ticket.updated",
        "ticket.moved",
        "comment.created",
        "comment.updated",
        "comment.deleted",
        "link.added",
        "link.updated",
        "link.removed",
        "attachment.added",
        "dm.created",
        "dm.answered",
        "agent_action.ambiguous",  # old events, served to human admins only (the visibility rule)
        "agent_action.expired",
        "ticket.archived",
        "ticket.unarchived",
        "release.created",
        "release.updated",
        "release.published",
        "release.deleted",
        "deploy.updated",
        "ticket.stalled",  # the watchdog's rows stay in the default feed
        "ticket.resumed",
        "report.created",  # a report written, and a comment on one (CL-498)
        "report.commented",
    }
)


class Envelope(Response):
    v: Literal[1] = 1
    seq: int
    ts: str
    type: EventType
    project: ProjectRef | None = None
    ticket: TicketRef | None = None
    actor: ActorRef
    recipient_ids: list[str] = []
    payload: dict[str, Any] = {}
    # Only on `notify=1` streams: why the event matters to the viewer (never their own actions).
    notify: NotifyType | None = None
    # CL-774: only beside `notify: coordinator_blocked`: the coordinator's agent id, the page a
    # click on that notice opens (the lane's own name may be no agent's, or another's). Left out
    # when empty, so every other envelope (the activity feed's items too) is what it was.
    notify_agent_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class Heartbeat(Response):
    """`seq` is the last committed seq already sent on this stream, never ahead of it."""

    v: Literal[1] = 1
    type: Literal["heartbeat"] = "heartbeat"
    seq: int
    ts: str
    # CL-406: the sealed cursor, only on a stream that can seal one. `stream.heartbeat()` builds the
    # line by hand and puts `ts` last, so this class only describes it
    cursor: str | None = None


class AgentUpdatedPayload(Response):
    """`agent.updated`: an agent's row changed (a flag, the lead, the coordinator, the launcher);
    the UI refetches it. `on_behalf_of` and `delegation_id` join a delegated write."""

    agent_id: str
    on_behalf_of: str | None = None
    delegation_id: str | None = None


class LaneAlertPayload(Response):
    """`lane.alert`: ids and closed categories, never screen text. Admins and `lead_id` see it."""

    id: str
    display_seq: int
    session: str
    name: str
    kind: str
    category: str
    state: str
    suppressed_reason: str | None = None
    lead_id: str | None = None
    ticket_key: str | None = None
    ticket_basis: str


class LaneUpdatedPayload(Response):
    """`lane-watch.updated`: the lane state of a host changed (the UI refetches it); at most one
    per 5 s per host."""

    host: str
    changed: int


class DeliveryCreatedPayload(Response):
    delivery_id: str
    recipient_id: str
    reason: DeliveryReason


class DeliveryUpdatedPayload(Response):
    delivery_id: str
    state: DeliveryState
    code: str | None = None  # CL-925: ended unsent: `settled_without_delivery`, `read_by_recipient`


class CommentEventPayload(Response):
    comment_id: str
    parent_id: str | None = None
    url: str | None = None


class ReportEventPayload(Response):
    """`report.*` (CL-498): ids and small facts only, never a title, summary or body."""

    report_id: str
    number: int
    comment_id: str | None = None
    parent_id: str | None = None
    source: str | None = None
    changed: list[str] | None = None


class ThreadChangedPayload(Response):
    """`thread.changed` (CL-969): only which thread; the page asks for the rest."""

    thread_id: str


class ThreadWrittenPayload(Response):
    """`thread.written` (CL-969): the thread and the number of the message. Never its text and never
    the title: an admin can erase those, and an event stays."""

    thread_id: str
    number: int


class ReleaseCreatedPayload(Response):
    release_id: str
    number: int
    count: int


class ReleaseUpdatedPayload(Response):
    release_id: str
    revision: int
    changed: list[str]
    code: str | None = None  # `publish_requested` | `publish_withdrawn`


class ReleasePublishedPayload(Response):
    release_id: str
    revision: int
    version: str | None = None


class ReleaseDeletedPayload(Response):
    release_id: str
    tombstone: bool


class StallMember(Response):
    name: str
    status: str


class TicketStalledPayload(Response):
    """Actor `system`. At onset always (`nudge` 0), and once per later nudge (`nudge` N)."""

    ticket: str
    agent: str
    episode: int
    reason: Literal["stalled", "attention"]
    quiet_since: str
    quiet_minutes: int
    members: list[StallMember]
    nudge: int


class TicketResumedPayload(Response):
    """Actor `system`. When the state clears; keeps the detached delivery for audit."""

    ticket: str
    agent: str
    episode: int
    resolution: Literal["activity", "attending", "excluded", "reassigned"]
    minutes: int
    delivery_id: str | None = None


class EventsResponse(Response):
    events: list[Envelope]
    last_seq: int


class ProjectAccessRevisedPayload(Response):
    """`project-access.revised` (CL-853): a project's access got a new revision. `plan_kind` is
    one of migration 115's closed list: seed, new_project, new_person, demotion, promotion, save,
    restore, compat (a legacy recomputation), lead_triage, marking, conversion, definition. Ids
    only: what changed is read from the revision."""

    project_id: str
    revision: int
    plan_kind: str
    operation_id: str
    on_behalf_of: str | None = Field(default=None, exclude_if=lambda value: value is None)
    delegation_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class ProjectAccessLeadTriagePayload(Response):
    """`project-access.lead_triage` (CL-853 §2.12): Lead triage was granted to or ended for the
    designated lead agent, by the fact change that `trigger` names."""

    project_id: str
    agent_id: str
    change: Literal["granted", "ended"]
    trigger: str


class ProjectAccessDefinitionSavedPayload(Response):
    """`project-access.definition_saved` (CL-853 §2.13): a role's contents or a status rule of a
    project were saved, as the revision named."""

    project_id: str
    revision: int


class RestrictionUpdatedPayload(Response):
    """`restriction.updated` (CL-853 §2.4): a person was marked restricted (`set`) or converted
    (`cleared`), as the restriction event `seq`."""

    principal_id: str
    event: Literal["set", "cleared"]
    seq: int


class PluginLeftOutPayload(Response):
    """`plugin.left_out` (CL-915): an installed plugin no longer fits this version, so the server
    started without it. Written once per plugin and version; `reason` is the loader's word."""

    plugin_id: str
    version: str
    reason: LeftOutReason


class IntakeNoticePayload(Response):
    """`intake.notice` (CL-856): something happened to a request, or its rules were published.
    Served to `recipient_id` alone. Never a title or a text; `key` is null for the rules."""

    recipient_id: str
    what: Literal[
        "request",
        "question",
        "accepted",
        "declined",
        "reply",
        "answered",
        "followup",
        "reply_kept",
        "reply_new",
        "reply_refused",
        "ticket_rejected",
        "ticket_reopened",
        "person_needed",
        "correction_waiting",
        "correction_retracted",
        "withdrawn",
        "correction_confirmed",
        "correction_refused",
        "correction_lapsed",
        "correction_erased",
        "policy_published",
        "prompt_published",
        "rules_looser",
        "record_stopped",
        "record_off",
        "erase_waits",
    ]
    key: str | None
    # of `rules_looser`: the classes that ask less now, and how many open requests still have a
    # class that asks for a person
    classes: list[str] = []
    held: int | None = None
