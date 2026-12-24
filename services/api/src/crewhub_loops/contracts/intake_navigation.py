"""Private, per-session navigation hints. No titles or other request content."""

from typing import Literal

from crewhub_loops.contracts.common import Response
from crewhub_loops.contracts.intake import Destination

IntakePage = Literal["requests", "inbox", "policies", "prompts", "visibility", "notices"]


class IntakeProjectOut(Response):
    project_id: str
    slug: str
    name: str
    pages: list[IntakePage]
    # False: switched off here. Triagers and project admins still read the requests, and nobody
    # can do anything with them
    active: bool
    review_targets: list[str]
    review_keys: dict[str, str]  # the number of each of them, such as AL-1
    waiting: int  # requests the caller can do something with now; never their own
    # Open requests that lose their classes, or an open change of them, when guardrails or
    # instructions are published. For who may publish; else 0
    classified: int
    # Open requests with a class that asks for a person: it keeps that whatever is published.
    # For who may publish; else 0
    held: int
    # Nobody here may handle a sensitive request. For who publishes or reads the inbox; else false
    second_person_missing: bool
    # Nothing can be changed here now, everything stays readable: a sentence for this reader
    standstill: str | None = None
    # The last closing is not written down, so an older backup would not be noticed: for an admin
    unmarked: str | None = None
    # What requesters see is still to be chosen; for who chooses it or reads the inbox, else false
    choose: bool = False
    # Each kind the project knows and its rule, for whoever may name them; else empty
    classes: dict[str, Literal["allow", "needs_human", "refuse"]]
    can_submit: bool
    can_reply: bool
    can_classify: bool
    can_decline: bool
    destinations: list[Destination]


class IntakeNoticeOut(Response):
    """What happened to one of the caller's own requests: its number, never a text."""

    key: str
    project: str
    what: Literal[
        "question",
        "accepted",
        "declined",
        "reply",
        "reply_kept",
        "reply_new",
        "reply_refused",
        "ticket_rejected",
        "ticket_reopened",
    ]
    at: str


class IntakeDirectoryOut(Response):
    person_id: str
    restricted: bool
    projects: list[IntakeProjectOut]
    # of a restricted person, who has no stream of events: the last week, newest first
    notices: list[IntakeNoticeOut] = []
