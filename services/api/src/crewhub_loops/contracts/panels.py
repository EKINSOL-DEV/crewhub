"""Folded cards of the ticket page's side column (CL-525): one map per person."""

from crewhub_loops.contracts.common import Request, Response


class PanelPrefs(Response):
    """Every card the person has set, by key (`ticket.latest`); a missing card is open."""

    panels: dict[str, bool]


class PutPanelRequest(Request):
    folded: bool
