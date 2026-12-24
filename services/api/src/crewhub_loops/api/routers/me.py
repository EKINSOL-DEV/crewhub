"""`/api/me/waiting` for people and `/api/agents/me/queue` for agents (PLAN §2)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from crewhub_loops.api.serializers import TicketBatch, delivery_out
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_agent, require_human
from crewhub_loops.contracts.activity import ActivitySeenRequest, ActivitySeenResponse
from crewhub_loops.contracts.deliveries import QueueResponse
from crewhub_loops.contracts.notifications import NotificationPrefs, PatchNotificationsRequest
from crewhub_loops.contracts.panels import PanelPrefs, PutPanelRequest
from crewhub_loops.contracts.sidebar import PutSidebarRequest, SidebarPrefs
from crewhub_loops.contracts.tickets import WaitingResponse
from crewhub_loops.domain import activity_seen, delivery_summary
from crewhub_loops.domain import deliveries as delivery_service
from crewhub_loops.domain import notifications as notify_service
from crewhub_loops.domain import panels as panel_service
from crewhub_loops.domain import sidebar as sidebar_service
from crewhub_loops.domain import tickets as ticket_service
from crewhub_loops.plugins.loader import PluginRegistry

MOUNT_ORDER = 490  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/me/waiting")
def waiting(
    principal: Annotated[Principal, Depends(require_human)], state: StateDep
) -> WaitingResponse:
    rows = ticket_service.waiting_for(state.db, principal.id)
    return WaitingResponse(tickets=TicketBatch(state.db, rows).summaries())


@router.get("/agents/me/queue")
def queue(
    principal: Annotated[Principal, Depends(require_agent)],
    state: StateDep,
    line: Annotated[int | None, Query(ge=1)] = None,
) -> QueueResponse:
    """`line`: only the deliveries that the typed line `[ev N]` stands for, no tickets (CL-929)."""
    if line is not None:
        found = delivery_summary.of_line(state.db, principal.id, line)
        return QueueResponse(
            deliveries=[delivery_out(r) for r in found],
            tickets=[],
            since=delivery_summary.since(state.db, found),
        )
    deliveries, tickets = delivery_service.queue(state.db, principal.id)
    return QueueResponse(
        deliveries=[delivery_out(r) for r in deliveries],
        tickets=TicketBatch(state.db, tickets).summaries(),
    )


@router.get("/me/notifications")
def get_notifications(
    principal: Annotated[Principal, Depends(require_human)], state: StateDep
) -> NotificationPrefs:
    return notify_service.get_prefs(state.db, principal.id)


@router.patch("/me/notifications")
def patch_notifications(
    body: PatchNotificationsRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> NotificationPrefs:
    """Switch types on or off and set or clear do-not-disturb; what is not sent stays."""
    fields = body.model_fields_set
    kwargs = {"dnd_until": body.dnd_until} if "dnd_until" in fields else {}
    return notify_service.update_prefs(
        state.db,
        principal.id,
        types=None if body.types is None else dict(body.types.items()),
        **kwargs,
    )


@router.get("/me/sidebar")
def get_sidebar(
    principal: Annotated[Principal, Depends(require_human)], state: StateDep
) -> SidebarPrefs:
    return sidebar_service.get_prefs(state.db, principal.id)


@router.put("/me/sidebar")
def put_sidebar(
    body: PutSidebarRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> SidebarPrefs:
    """Replace the caller's favourites and project order."""
    return sidebar_service.put_prefs(state.db, principal.id, body)


@router.put("/me/activity-seen")
def put_activity_seen(
    body: ActivitySeenRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> ActivitySeenResponse:
    """Mark the feed as seen up to `seq`; an older value never moves the marker back."""
    return ActivitySeenResponse(seq=activity_seen.mark_seen(state.db, principal.id, body.seq))


@router.get("/me/panels")
def get_panels(
    principal: Annotated[Principal, Depends(require_human)], state: StateDep
) -> PanelPrefs:
    """The caller's folded cards of the ticket page's side column (CL-525)."""
    return panel_service.get_prefs(state.db, principal.id)


@router.put("/me/panels/{panel}")
def put_panel(
    panel: Annotated[str, Path(max_length=80)],
    body: PutPanelRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> PanelPrefs:
    """Fold or open one card: a core card key or `plugin:<id>:<card>` of an installed plugin."""
    registry = state.services.get("plugins")
    cards = (
        {(i.manifest.id, c) for i in registry.list() for c in i.manifest.contributes.ticket_cards}
        if isinstance(registry, PluginRegistry)
        else set()
    )
    panel_service.check_panel(panel, cards)
    return panel_service.put_pref(state.db, principal.id, panel, body.folded)
