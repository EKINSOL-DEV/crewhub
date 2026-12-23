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
    can_submit: bool
    can_reply: bool
    can_classify: bool
    can_decline: bool
    destinations: list[Destination]


class IntakeNoticeOut(Response):
    """What happened to one of the caller's own requests: its number, never a text."""

    key: str
    project: str
    what: Literal["question", "accepted", "declined", "reply"]
    at: str


class IntakeDirectoryOut(Response):
    person_id: str
    restricted: bool
    projects: list[IntakeProjectOut]
    # of a restricted person, who has no stream of events: the last week, newest first
    notices: list[IntakeNoticeOut] = []
