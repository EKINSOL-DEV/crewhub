"""Threads (CL-969): conversations of a project between people, its lead and its outside agents."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Page, PrincipalRef, ProjectRef, Request, Response


class ThreadOut(Response):
    id: str
    project: ProjectRef
    title: str
    author: PrincipalRef
    created_at: str
    last_message_at: str
    messages: int  # also the number of the last one
    unread: int  # by whoever asks
    # How far it came with the lead of the project: `lead_told`: a line about it was typed for the
    # lead after the last message; `lead_read_to`: the number up to which the lead has read.
    lead: PrincipalRef
    lead_told: bool
    lead_read_to: int


class ThreadMessageOut(Response):
    number: int
    author: PrincipalRef
    spoken: str
    longer: str
    created_at: str


class ThreadsResponse(Page):
    threads: list[ThreadOut]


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


class OpenThreadRequest(WriteThreadRequest):
    title: str


class ReadThreadRequest(Request):
    read_to: Annotated[int, Field(ge=1, le=2**53)]
