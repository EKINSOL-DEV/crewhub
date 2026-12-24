"""The request behind an accepted ticket, as everybody who may read that ticket is shown it.

Read from Intake each time, never copied, so what goes there is gone here. It needs no switch and
no role of Intake: the ticket was accepted, and whoever reads the ticket reads what was asked."""

import sqlite3
from dataclasses import dataclass, replace

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import intake_views as views
from crewhub_loops.domain import outside
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.intake_erase import Removals, of_request
from crewhub_loops.domain.intake_files import File
from crewhub_loops.domain.intake_notices import DAMAGED


@dataclass(frozen=True)
class Said:
    author: str | None  # None: the requester, for an agent
    from_outside: bool
    body: str
    files: tuple[File, ...]
    at: str


@dataclass(frozen=True)
class OnTicket:
    title: str | None  # of the request, when the ticket has another one now
    unchanged: bool  # the description of the ticket is still the text of the request
    messages: tuple[Said, ...]  # the first one is the request itself; none: no request
    gone: Removals = Removals(None, ())
    source: tuple[str, int] | None = None  # the request and its version, for who may erase it


def of_ticket(reader: Reader, ticket: sqlite3.Row, *, names: bool) -> OnTicket:
    """`names`: say who the requester is. A ticket that did not begin as a request has nothing."""
    ident, project = str(ticket["id"]), str(ticket["project_id"])
    if ident not in outside.tickets(reader, [ident]):
        return OnTicket(None, False, ())
    try:
        row = reader.query_one(
            "SELECT request_id FROM p_intake_requests WHERE project_id = ? AND number = ?",
            (project, ticket["number"]),
        )
        if row is None:
            raise LookupError("No request")
        request = str(row["request_id"])
        events = store.history(reader, project, request)
        decision = views.decision(events)
        if decision is None or decision.payload.get("ticket_id") != ident:
            raise LookupError("Another ticket")
        url = f"/api/tickets/{ident}/request/files/"
        title, erased = str(events[0].payload["title"]), events[0].erased
        return OnTicket(
            None if erased or title.split() == str(ticket["title"]).split() else title,
            not erased
            and str(ticket["body_text"]).split() == str(events[0].payload["body"]).split(),
            tuple(
                Said(
                    None if e.kind != "ask" and not names else said.author,
                    e.kind != "ask",
                    said.body,
                    tuple(replace(f, url=url + f.id) for f in said.files),
                    e.created_at,
                )
                for e in (events[0], *views.shared(events))
                for said in (views.message(reader, project, request, e),)
            ),
            of_request(reader, project, request, known=None if names else ()),
            (request, events[-1].revision),
        )
    except (*DAMAGED, sqlite3.DatabaseError):
        raise ApiError("unavailable", "The request of this ticket cannot be read now") from None
