"""CL-856: an agent's program says that it shows which text came from outside.

An older command line prints such a text without the mark, and the agent takes it for one of ours.
It cannot tell us so itself; it is known by the header that it does not send. This helps against an
old program, it is no lock: whoever sends the header by hand gets the text. People read it on the
page, which shows the mark."""

import sqlite3
from typing import Annotated

from fastapi import Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import ticket_detail
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, PrincipalDep
from crewhub_loops.contracts.tickets import TicketResponse

HEADER = "Crewhub-Shows-Outside"


def shows_outside(request: Request, principal: PrincipalDep) -> bool:
    return principal.is_human or request.headers.get(HEADER) == "1"


ShowsOutside = Annotated[bool, Depends(shows_outside)]


def refuse_unmarked(shows: bool, from_outside: bool) -> None:
    """The last thing before an answer goes out; `from_outside`: whether it holds such a text."""
    if from_outside and not shows:
        raise ApiError(
            "client_too_old",
            "This text comes from outside, or crewhub cannot tell now whether it does, and this"
            " crewhub command is too old to say so. Update crewhub on this computer, then try"
            " again.",
        )


def written(
    state: AppState, row: sqlite3.Row, request: Request, principal: Principal
) -> TicketResponse:
    """What a write on a ticket that was there already answers. The write is done, so an older
    program is not refused (it would do it again): the description is left out, and `from_outside`
    says that there is one."""
    ticket = ticket_detail(state.db, row, principal)
    if ticket.from_outside and not shows_outside(request, principal):
        ticket = ticket.model_copy(update={"body": None, "body_markdown": None})
    return TicketResponse(ticket=ticket)
