"""Ticket progress (CL-8): short agent status updates shown on the ticket's Progress tab."""

from typing import Annotated, Literal

from pydantic import AfterValidator

from crewhub_loops.contracts.common import Page, PrincipalRef, Request, Response
from crewhub_loops.textsafe import clean_text, has_key

ProgressKind = Literal["start", "update", "done", "question"]
ProgressSource = Literal["herdr", "cli"]

PROGRESS_KINDS: tuple[str, ...] = ("start", "update", "done", "question")
PROGRESS_TEXT_MAX = 200


def _valid_text(value: str) -> str:
    text = clean_text(value)
    if not text:
        raise ValueError("text must not be empty")
    if len(text) > PROGRESS_TEXT_MAX:
        raise ValueError(f"text is limited to {PROGRESS_TEXT_MAX} characters")
    if has_key(text):
        raise ValueError("text must not contain a key")
    return text


def checked_progress_text(value: str) -> str:
    """CL-624: the progress text check (`ProgressRequest.text`) for a writer that is not the route
    (an automation's question card): the same cleaning, length and key rule, or ValueError."""
    return _valid_text(value)


class ProgressItem(Response):
    id: int
    agent: PrincipalRef
    kind: ProgressKind
    text: str  # a worker's line reads `<worker>: <line>`
    worker: str | None = None  # the worker that wrote it under `agent` (the lead), else null
    source: ProgressSource
    created_at: str
    ticket_key: str | None = None  # a parent's page: the open subtask the line belongs to


class ProgressResponse(Page):
    progress: list[ProgressItem]


class ProgressCreated(Response):
    progress: ProgressItem
    # CL-134, a question card: the person the ticket waits on after the line (null: nobody, or an
    # agent) and whether this line parked it there (false: it already did, or another person's
    # wait was kept).
    waiting_on: PrincipalRef | None = None
    wait_changed: bool = False


class ProgressRequest(Request):
    """`POST /api/tickets/{ref}/progress`: at most 200 characters, whitespace collapsed."""

    text: Annotated[str, AfterValidator(_valid_text)]
    kind: ProgressKind | None = None
    # CL-134: the person a `question` card asks (default: the ticket's creator when a person)
    addressee: str | None = None
