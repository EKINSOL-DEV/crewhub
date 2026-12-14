"""The owner's bound requests that wait for a click (CL-240): what the card in the chat says."""

from crewhub_loops.contracts.common import Response


class PendingFact(Response):
    name: str
    value: str


class PendingRequestOut(Response):
    id: str
    message_id: str  # the owner's message the request is bound to: the card sits next to it
    agent: str  # the lead that asks
    agent_name: str
    action: str  # `agents.create`, `restart`, ... (the card says it in plain words)
    target: str
    expires_at: str
    text: str  # a short excerpt of the owner's own message
    facts: list[PendingFact] | None = (
        None  # the plain lines of the bound body the card shows (a few actions)
    )


class PendingRequestsResponse(Response):
    requests: list[PendingRequestOut]
