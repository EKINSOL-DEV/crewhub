"""The Intake routes and their directory, bound to the host of this server."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import human_routes, private
from crewhub_loops.api.intake_lead import DeskOf, lead_routes
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.intake_navigation import IntakeDirectoryOut
from crewhub_loops.domain.intake_desk import LeadDesk
from crewhub_loops.domain.intake_lead import Preview
from crewhub_loops.domain.intake_navigation import Look, directory, nowhere
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import verified_storage

type IntakeHostOf = Callable[[AppState], IntakeHost | None]


@dataclass(frozen=True)
class Current:
    """Finds the host of the server that answers. A class and not a function inside: the list of
    routes prints it, and that text must be the same at every start."""

    host: IntakeHost | IntakeHostOf

    def __call__(self, state: AppState) -> IntakeHost | None:
        found = self.host if isinstance(self.host, IntakeHost) else self.host(state)
        if found is not None and found.app is not state:
            raise ApiError("unavailable", "Intake is unavailable")
        return found

    def __repr__(self) -> str:
        return "the Intake of this server"


@dataclass(frozen=True)
class CurrentDesk:
    """The same for the desk of the project's lead."""

    find: DeskOf

    def __call__(self, state: AppState) -> LeadDesk | None:
        return self.find(state)

    def __repr__(self) -> str:
        return "the lead's desk of this server"


def application_routes(
    host: IntakeHost | IntakeHostOf | None = None,
    *,
    preview: Preview | None = None,
    desk: LeadDesk | DeskOf | None = None,
) -> APIRouter:
    """`host`: the one to use, or how to find the one of the running server. Without a host the
    directory is empty and every other route answers `unavailable`."""
    router = APIRouter()
    if host is None:
        return router

    current = Current(host)

    @router.get("/api/intake", dependencies=[Depends(private)])
    def navigation(
        state: StateDep, actor: Annotated[Principal, Depends(require_human)]
    ) -> IntakeDirectoryOut:
        found = current(state)
        # Every page of the web asks this: nothing else is read while Intake was on nowhere
        if found is None or not state.db.query_one(
            "SELECT 1 FROM project_plugins WHERE plugin_id = 'intake' LIMIT 1"
        ):
            return nowhere(actor)
        with state.db.reading() as window:
            return directory(Look(window, verified_storage(state.db)), actor, found)

    # One flat router: the start reads the routes of a router file, not of one nested in it
    found = desk if desk is None or isinstance(desk, LeadDesk) else CurrentDesk(desk)
    if found is not None:
        router.routes.extend(lead_routes(found).routes)
    router.routes.extend(human_routes(current, preview=preview or found).routes)
    return router
