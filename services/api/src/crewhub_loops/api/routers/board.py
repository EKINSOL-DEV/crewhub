"""Board columns per project (PLAN §2, §6)."""

from fastapi import APIRouter, Depends

from crewhub_loops.api.routers.tickets import FilterDep
from crewhub_loops.api.serializers import TicketBatch
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep, require_user
from crewhub_loops.contracts.tickets import BoardColumn, BoardResponse
from crewhub_loops.domain.board import board_columns
from crewhub_loops.domain.ready_for_deploy import COLUMN as READY_COLUMN

MOUNT_ORDER = 320  # CL-592.1: where create_app mounts this router (today's order)
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "viewer_read": [
        ("GET", "/api/board/{slug}"),
    ],
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


@router.get("/board/{slug}")
def get_board(slug: str, flt: FilterDep, state: StateDep, principal: PrincipalDep) -> BoardResponse:
    columns = board_columns(state.db, slug, flt)
    if flt.status:  # a status filter hides the other columns (the virtual one is In progress)
        columns = [
            (column, rows)
            for column, rows in columns
            if ("in_progress" if column == READY_COLUMN else column) in flt.status
        ]
    batch = TicketBatch(
        state.db,
        [row for _, rows in columns for row in rows],
        person_id=principal.id
        if principal.is_human
        else None,  # CL-524 S3: only a person has a mark
    )
    cards = {str(card.id): card for card in batch.cards()}
    return BoardResponse(
        columns=[
            BoardColumn(
                status="in_progress" if column == READY_COLUMN else column,  # type: ignore[arg-type]
                column=column,
                tickets=[cards[str(r["id"])] for r in rows],
            )
            for column, rows in columns
        ]
    )
