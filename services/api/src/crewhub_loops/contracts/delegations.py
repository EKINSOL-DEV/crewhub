"""The owner's bound requests that wait for a click (CL-240): what the card in the chat says."""

from typing import Literal

from crewhub_loops.contracts.common import Response


class PendingFact(Response):
    name: str
    value: str
    full: str | None = None  # the whole text, when `value` is a shortened one: the card opens it


class PendingRequestOut(Response):
    id: str
    message_id: str  # the owner's message the request is bound to: the card sits next to it
    agent: str  # the lead that asks: its fixed name, from the key that asked
    agent_name: str  # its shown name, on one line and cut short
    action: str  # `agents.create`, `restart`, ... (the card says it in plain words)
    target: str
    expires_at: str
    text: str  # a short excerpt of the owner's own message
    facts: list[PendingFact] | None = (
        None  # the plain lines of the bound body the card shows (a few actions)
    )
    # why a confirm is refused: no lines, a name it cannot show exactly, or something changed since
    only_decline: Literal["no_lines", "unclear", "changed"] | None = None
    # CL-958, for the list of all requests: the project's short name, "all projects", or none
    project: str | None = None
    message_at: str | None = None  # when the owner wrote the message the request is bound to


class ConfirmedRequestOut(PendingRequestOut):
    """A request the owner confirmed and nobody has used. `expires_at` is when it stops being valid;
    `overdue`: that has passed, and the owner can still withdraw it."""

    confirmed_at: str
    overdue: bool


class PendingRequestsResponse(Response):
    requests: list[PendingRequestOut]
    confirmed: list[ConfirmedRequestOut]


class WithdrawnResponse(Response):
    outcome: Literal["withdrawn", "used", "expired"]
