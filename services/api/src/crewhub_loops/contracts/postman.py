"""CL-416: the state of the postman, one fixed word (GET /api/postman)."""

from typing import Literal

from crewhub_loops.contracts.common import Response

PostmanState = Literal[
    "running", "no_lane", "needs_login", "watcher_silent", "limited", "gone", "unknown"
]


class PostmanOut(Response):
    """`unknown` = nothing is known yet (no watcher ever reported): the page says nothing.
    `since` is the moment a not-running state began, when the server knows it. No name, pane,
    host or path."""

    state: PostmanState
    since: str | None = None
