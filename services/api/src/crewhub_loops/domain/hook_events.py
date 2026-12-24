"""CL-852 (S5): the declarations of the events a feature may subscribe to, built from the server's
CLOSED lists (`contracts/events.py`), never typed again: a new event type or a changed visibility
reaches the hook registry by itself, and a test holds the two equal. Nothing here imports the
hooks package: the declarations are plain tuples the plugin loader's helper hands to it."""

from crewhub_loops.contracts.events import ADMIN_EVENT_TYPES, EVENT_TYPES, FEED_TYPES

# The payload models `contracts/events.py` has, by event type. Not every type has one; a type
# without is declared with no schema name. A test holds every name to a real model and every key
# to a declared type.
PAYLOAD_SCHEMAS: dict[str, str] = {
    "agent.updated": "AgentUpdatedPayload",
    "lane.alert": "LaneAlertPayload",
    "lane-watch.updated": "LaneUpdatedPayload",
    "delivery.created": "DeliveryCreatedPayload",
    "delivery.updated": "DeliveryUpdatedPayload",
    "release.created": "ReleaseCreatedPayload",
    "release.updated": "ReleaseUpdatedPayload",
    "release.published": "ReleasePublishedPayload",
    "release.deleted": "ReleaseDeletedPayload",
    "ticket.stalled": "TicketStalledPayload",
    "ticket.resumed": "TicketResumedPayload",
    "project-access.revised": "ProjectAccessRevisedPayload",
    "project-access.lead_triage": "ProjectAccessLeadTriagePayload",
    "project-access.definition_saved": "ProjectAccessDefinitionSavedPayload",
    "restriction.updated": "RestrictionUpdatedPayload",
    "plugin.left_out": "PluginLeftOutPayload",
    "intake.notice": "IntakeNoticePayload",
    **{
        t: "ReportEventPayload"
        for t in EVENT_TYPES
        if t.startswith("report.") and t not in {"report.comment_updated", "report.comment_deleted"}
    },
}


def event_declarations() -> tuple[tuple[str, bool, bool, str | None], ...]:
    """(type, on the admin list, in the activity feed, payload schema name) for every event type,
    in the list's order."""
    admin = frozenset(ADMIN_EVENT_TYPES)
    return tuple((t, t in admin, t in FEED_TYPES, PAYLOAD_SCHEMAS.get(t)) for t in EVENT_TYPES)
