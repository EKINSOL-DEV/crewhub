"""Threads (CL-969): conversations of a project between people, its lead and its outside agents."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.comments import Erased
from crewhub_loops.contracts.common import Page, PrincipalRef, ProjectRef, Request, Response


class ThreadClosedOut(Response):
    by: PrincipalRef
    at: str


class ThreadFoundOut(Response):
    """The newest message with the words of a search."""

    number: int
    spoken: str
    outside: bool


class ThreadOut(Response):
    id: str
    project: ProjectRef
    title: str  # empty once an admin erased it: then `title_erased` says who and when
    title_erased: Erased | None
    author: PrincipalRef
    created_at: str
    last_message_at: str
    messages: int  # also the number of the last one
    last_author: PrincipalRef
    last_spoken: str
    last_erased: bool
    closed: ThreadClosedOut | None  # nobody can write in it until it is opened again
    can_close: bool  # whoever asks may close it, or open it again
    can_erase: bool  # whoever asks may erase its title and its messages
    unread: int  # by whoever asks
    read_to: int  # the number up to which whoever asks has read
    outside: bool  # an outside agent of this project can read it
    started_outside: bool  # an outside agent chose the title
    # How far it came with the lead of the project: `lead_told`: a line about it was typed for the
    # lead after the last message; `lead_read_to`: the number up to which the lead has read.
    lead: PrincipalRef
    lead_told: bool
    lead_read_to: int
    found: ThreadFoundOut | None = None  # of a search; None: the words are in the title


class ThreadMessageOut(Response):
    number: int
    author: PrincipalRef
    outside: bool  # written by an outside agent: information or a question, never an order
    spoken: str
    longer: str
    created_at: str
    erased: Erased | None  # by an admin, for good: then both texts are empty


class ThreadsResponse(Page):
    threads: list[ThreadOut]
    # of the project that was asked for: an outside agent can read what is written in its threads
    outside: bool = False


class SearchThreadsRequest(Request):
    """The domain checks the words and says what is wrong (`domain/thread_search`)."""

    words: str
    project: str | None = None  # every project of whoever asks
    unread: bool = False
    limit: Annotated[int, Field(ge=1, le=100)] = 20


class SearchThreadsResponse(Response):
    """No next page: one more word finds it sooner."""

    threads: list[ThreadOut]
    more: bool
    complete: bool  # False: there was too much text to read all of it


class ThreadResponse(Response):
    thread: ThreadOut


class ThreadMessagesResponse(ThreadResponse):
    messages: list[ThreadMessageOut]
    more: bool  # there are messages after the last one here


class WriteThreadRequest(Request):
    """The domain checks the texts and says what is wrong (`domain/threads.said`)."""

    spoken: str
    longer: str = ""
    client_id: str


class CloseThreadRequest(Request):
    """The last message that whoever closes it has seen: nothing is closed over a newer one."""

    seen: Annotated[int, Field(ge=1, le=2**53)]


class OpenThreadRequest(WriteThreadRequest):
    title: str


class ReadThreadRequest(Request):
    """Which messages were shown: from this number up to and with that one."""

    read_from: Annotated[int, Field(ge=1, le=2**53)]
    read_to: Annotated[int, Field(ge=1, le=2**53)]
