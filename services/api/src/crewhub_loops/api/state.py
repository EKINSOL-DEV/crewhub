"""Process-wide state built in the lifespan and reached through `request.app.state.chl`.

Later modules expose `setup(state)`; the integration owner calls them from `main.create_app`.
"""

from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import Depends, Request

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings


@dataclass
class AppState:
    settings: Settings
    db: Database
    bus: Bus
    # Services registered by `setup(state)` hooks, by name (e.g. "auth", "links").
    services: dict[str, Any] = field(default_factory=dict)

    def public_url(self) -> str:
        """The base of every link crewhub writes into messages and notices. CL-347: in
        the desktop app, while the owner shares it over Tailscale (and an account
        exists), it is `https://<that name>`; the moment sharing is off it is the
        configured loopback address again."""
        from crewhub_loops.domain import desktop_sharing

        if desktop_sharing.available(self.settings):
            name = desktop_sharing.effective(self.db)
            if name is not None:
                return f"https://{name}"
        return self.settings.public_url


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.chl
    return state


StateDep = Annotated[AppState, Depends(get_state)]
