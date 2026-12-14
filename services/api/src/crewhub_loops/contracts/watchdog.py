"""`GET /api/watchdog` (PLAN-crewhub-loops-watchdog §2.6): the health and the open states."""

from crewhub_loops.contracts.auth import WatchdogHealth
from crewhub_loops.contracts.common import Response
from crewhub_loops.contracts.tickets import StallDetail, TicketSummary


class WatchdogItem(Response):
    """One open state: the ticket as a list row plus the whole stall."""

    ticket: TicketSummary
    stall: StallDetail


class WatchdogResponse(WatchdogHealth):
    open: list[WatchdogItem] = []
