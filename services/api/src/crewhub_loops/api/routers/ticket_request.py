"""What a person from outside asked, on the ticket it became (CL-856).

    GET /api/tickets/{ref}/request                  P  the request, its files and its conversation
    GET /api/tickets/{ref}/request/files/{file_id}  P  one of those files

For whoever may read the ticket, also when Intake was switched off since. A restricted person has
the page of their own requests instead. Internal notes, classes and reasons are never here."""

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import removals_out
from crewhub_loops.api.routers.attachments import UploadsDep, file_response
from crewhub_loops.api.shows_outside import ShowsOutside, refuse_unmarked
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.intake_api import IntakeEraseAtOut, TicketRequestOut, TicketSaidOut
from crewhub_loops.domain import intake_erase, intake_files, intake_on_ticket
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.domain.intake_look import looking
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.plugins.intake_package import current_host

MOUNT_ORDER = 305  # right after the tickets router
router = APIRouter(
    prefix="/api/tickets/{ref}/request",
    dependencies=[Depends(require_user), Depends(write_boundary)],
)


@router.get("")
def ticket_request(
    ref: str, state: StateDep, principal: PrincipalDep, shows: ShowsOutside, response: Response
) -> TicketRequestOut:
    ticket = ticket_service.get_ticket(state.db, ref)
    found = intake_on_ticket.of_ticket(state.db, ticket, names=principal.is_human)
    refuse_unmarked(shows, bool(found.messages))
    response.headers["Cache-Control"] = "private, no-store"
    erase, gone = None, found.gone
    if found.source and principal.is_human and (host := current_host(state)):
        with looking(state.db) as look:
            service = Intake(look, principal, str(ticket["project_id"]), host)
            erase = intake_erase.here(service, *found.source)
            if erase:
                gone = intake_erase.for_eraser(look, erase.project_id, erase.request_id, gone)
    request = (str(ticket["project_id"]), found.source[0]) if found.source else None
    return TicketRequestOut(
        title=found.title,
        unchanged=found.unchanged,
        messages=[TicketSaidOut.model_validate(m, from_attributes=True) for m in found.messages],
        gone=removals_out(state.db, gone, request),
        erase=IntakeEraseAtOut.model_validate(erase, from_attributes=True) if erase else None,
    )


@router.get("/files/{file_id}")
def ticket_request_file(
    ref: str, file_id: str, state: StateDep, service: UploadsDep, shows: ShowsOutside
) -> StreamingResponse:
    ticket = ticket_service.get_ticket(state.db, ref)
    found = intake_on_ticket.of_ticket(state.db, ticket, names=False)
    said = next((m for m in found.messages if any(f.id == file_id for f in m.files)), None)
    row = intake_files.stored(state.db, str(ticket["project_id"]), file_id) if said else None
    if said is None or row is None:
        raise ApiError("not_found", "File not found")
    refuse_unmarked(shows, said.from_outside)
    response = file_response(service, row, download=True)
    if said.from_outside:
        response.headers["X-Crewhub-From-Outside"] = "1"
    return response
