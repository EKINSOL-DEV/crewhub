"""CL-468: the installation's assistant, the agent the automation builder's chat talks to."""

from typing import Literal

from crewhub_loops.contracts.common import Request, Response


class AssistantRef(Response):
    """What anyone signed in gets: who the chat talks to."""

    id: str
    display_name: str


class AssistantPublic(Response):
    """`assistant` is null when there is none: nothing is set and the Inbox has no usable lead, or
    the setting points at an agent that is gone or switched off (never a silent fallback)."""

    assistant: AssistantRef | None


class AssistantOut(AssistantRef):
    # `setting`: the owner chose it (or the migration set it for the coordinator); `default`: the
    # Inbox lead
    source: Literal["setting", "default"]


class AssistantResponse(Response):
    """For an ADMIN (the Settings card) and the owner's PUT: the same, plus how it came to be and
    whether a setting is stored. A plain member never gets `source` or `stored` (they would tell
    the configuration state)."""

    assistant: AssistantOut | None
    stored: bool  # a setting is stored (it is what the owner sees and may clear)


class PutAssistantRequest(Request):
    """`agent_id` null clears the setting (back to the default, the Inbox lead)."""

    agent_id: str | None = None
