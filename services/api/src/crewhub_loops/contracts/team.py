"""Team overview snapshot (PLAN §2), written by the probe agent."""

from typing import Literal

from crewhub_loops.contracts.common import Response


class TeamAgent(Response):
    name: str
    status: str
    pane_id: str | None = None
    workspace_id: str | None = None
    context_line: str | None = None
    lead: str | None = None  # the registered `<stem>-lead` this agent works for, else null
    # `typed`: text in the input box; `unknown`: the box could not be read; null: nothing to say
    unsent_input: Literal["typed", "unknown"] | None = None


class TeamSession(Response):
    name: str
    agents: list[TeamAgent]


class TeamSnapshot(Response):
    v: Literal[1] = 1
    ts: str
    sessions: list[TeamSession]
