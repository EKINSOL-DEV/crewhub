"""Process-wide state built in the lifespan and reached through `request.app.state.chl`.

Later modules expose `setup(state)`; the integration owner calls them from `main.create_app`.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, Request

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import utcnow

if TYPE_CHECKING:
    from crewhub_loops.domain.feature_states import FeatureStateStore


def _new_feature_states() -> "FeatureStateStore":
    from crewhub_loops.domain.feature_states import (
        FeatureStateStore,
    )  # the domain imports this module

    return FeatureStateStore()


@dataclass
class AppState:
    settings: Settings
    db: Database
    bus: Bus
    # Services registered by `setup(state)` hooks, by name (e.g. "auth", "links").
    services: dict[str, Any] = field(default_factory=dict)
    # CL-851: the one interface to a project's feature state (and its per-project clean flag)
    feature_states: "FeatureStateStore" = field(default_factory=_new_feature_states)

    # CL-928: when the delivery watcher last asked whether something is due (it does so every few
    # seconds). Not stored: a server that just started gives it the same time as one that just asked
    watcher_asked_at: datetime = field(default_factory=utcnow)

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
