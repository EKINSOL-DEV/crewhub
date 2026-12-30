"""Browser notification preferences (CL-13): what a person hears about, and do-not-disturb."""

from typing import Literal

from crewhub_loops.contracts.common import Request, Response

NotifyType = Literal[
    "new_ticket",
    "waiting_on_me",
    "comment_on_mine",
    "mention",
    "status_mine",
    "agent_done_question",
    "watchdog",
    "coordinator_blocked",
    "agent_action_ambiguous",
    "agent_action_expired",
    "access_restriction",
    "plugin_left_out",
    "intake",
]

# Order = precedence when one event matches several types (the first enabled one is reported).
NOTIFY_TYPES: tuple[str, ...] = (
    "mention",
    "waiting_on_me",
    "new_ticket",
    "comment_on_mine",
    "status_mine",
    "agent_done_question",
    "watchdog",
    "coordinator_blocked",
    "agent_action_ambiguous",
    "agent_action_expired",
    "access_restriction",
    "plugin_left_out",
    "intake",
)
NOTIFY_DEFAULTS: dict[str, bool] = {
    "new_ticket": True,
    "waiting_on_me": True,
    "comment_on_mine": False,
    "mention": True,
    "status_mine": False,
    "agent_done_question": False,
    "watchdog": False,
    # CL-772: the owner only, when the coordinator's own lane waited on its terminal for 10 minutes
    "coordinator_blocked": True,
    "agent_action_ambiguous": True,
    "agent_action_expired": True,
    # CL-853 S3: the owner only, when an admin marked a person restricted or converted them back
    "access_restriction": True,
    # CL-915: human admins only, when the server started without an installed plugin
    "plugin_left_out": True,
    # CL-856: the people of a request, and the owner when its rules are published
    "intake": True,
}


class NotificationPrefs(Response):
    """Every type is present; `dnd_until` is null when do-not-disturb is off or has passed."""

    types: dict[NotifyType, bool]
    dnd_until: str | None


class PatchNotificationsRequest(Request):
    """Only the types sent change. `dnd_until: null` switches do-not-disturb off."""

    types: dict[NotifyType, bool] | None = None
    dnd_until: str | None = None
