"""CL-347: the desktop app shared over Tailscale (see `domain/desktop_sharing.py`,
`sharing_port.py`). Mounted ONLY
in the desktop app (`domain/desktop_sharing.available`): a server does not have these routes at
all (404 from routing), and ignores the `meta` row.

    GET /api/desktop/sharing   O  the stored name, whether it is in force, the sharing port
    and whether it is open
    PUT /api/desktop/sharing   O  {"host": "<machine>.<tailnet>.ts.net" | null}: the OWNER's
    signed-in session only
                                  (no agent key, no terminal
                                  login, no host key), an
                                  Origin is MANDATORY, one
                                  fixed
                                  name shape, refused until
                                  the first account exists. It
                                  opens the sharing port
                                  (409 when that port is taken) or, for null, closes it at once.
Both are the owner's signed-in session (the outside review, round 1, P2). A GET sends no Origin from
a browser (same origin) and a
cross-site page cannot read the answer, so only the PUT demands one; an Origin that is sent must
pass the guard.
"""

import asyncio
import logging
from collections.abc import Coroutine
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from crewhub_loops import service_profile
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState, get_state
from crewhub_loops.auth import still
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.desktop import SharingIn, SharingOut
from crewhub_loops.domain import desktop_sharing
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.sharing_port import SharingPort

log = logging.getLogger(__name__)
MOUNT_ORDER = None  # CL-592.1: create_app mounts it under its own condition
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    "desktop.sharing": {"host"},
}
router = APIRouter(prefix="/api")


def _owner_session(principal: Principal) -> None:
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)


def _out(sharing: SharingPort, state: AppState) -> SharingOut:
    return SharingOut(**desktop_sharing.view(state.db, state.settings.port, sharing.listening))


@router.get("/desktop/sharing")
async def get_sharing(
    request: Request,
    principal: Annotated[Principal, Depends(require_human)],
    state: Annotated[AppState, Depends(get_state)],
) -> SharingOut:
    _owner_session(principal)
    # The shared pool, like every other route, here and at a change: no thread of its own per call.
    await state.db.workers.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
    return await state.db.workers.run_sync(_out, request.app.state.sharing, state)


@router.put("/desktop/sharing")
async def put_sharing(
    request: Request,
    body: SharingIn,
    principal: Annotated[Principal, Depends(require_human)],
    state: Annotated[AppState, Depends(get_state)],
) -> SharingOut:
    _owner_session(principal)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    if state.settings.service_profile and body.host is not None:
        # CL-536 §2/§6a: the same guard as at install, BEFORE anything is stored or bound: the
        # policy for BOTH ports and the Tailscale Serve mapping
        problems = await state.db.workers.run_sync(service_profile.sharing_problems, state.settings)
        if problems:
            raise ApiError("conflict", f"Sharing cannot be switched on: {problems[0]}", status=409)
    if body.host is None:
        still.only_takes_away()
    # The stored write and the reconcile that follows it are ONE step (CL-356, the outside review
    # round 1, P2): a request that came in over the sharing listener is cancelled when that listener
    # closes, and a cancel between the two would leave the database and the port disagreeing.
    return await _unsplit(
        _change(
            state,
            request.app.state.sharing,
            principal.id,
            state.settings.owner_user_id,
            body.host,
        ),
        pending=state.services.setdefault("sharing_changes", set()),
    )


def _log_detached(task: "asyncio.Future[SharingOut]") -> None:
    """The caller of a step went away (its request was cancelled) and nobody awaits the step:
    an error of it gets ONE log line (the error's name only: no value, no name of the owner's
    choice), not silence."""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.warning(
            "sharing: a change whose request was cancelled failed (%s)", type(error).__name__
        )


async def _unsplit(
    step: Coroutine[Any, Any, SharingOut],
    *,
    pending: set[asyncio.Future[SharingOut]] | None = None,
) -> SharingOut:
    """Run `step` as a task of its own, shielded: if the caller is cancelled the step still
    runs to its end."""
    task = asyncio.ensure_future(step)
    if pending is not None:
        # A disconnected caller can leave a shielded database write behind at shutdown.
        pending.add(task)
        task.add_done_callback(pending.discard)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(
            _log_detached
        )  # the awaiting is over: whatever the step ends with is logged once
        raise


async def _change(
    state: AppState, sharing: SharingPort, actor_id: str, owner: str, host: str | None
) -> SharingOut:
    """The write, then the reconcile: the port ends as the database says whatever happens
    between."""
    wanted = partial(desktop_sharing.wanted, state.db)
    await state.db.workers.run_sync(
        desktop_sharing.set_host,
        state.db,
        state.bus,
        actor_id=actor_id,
        owner_user_id=owner,
        host=host,
    )
    try:
        await sharing.reconcile(wanted)
    except OSError as exc:  # the sharing port is taken: sharing stays off, nothing is half done
        await state.db.workers.run_sync(
            desktop_sharing.set_host,
            state.db,
            state.bus,
            actor_id=actor_id,
            owner_user_id=owner,
            host=None,
        )
        await sharing.reconcile(wanted)
        raise ApiError(
            "conflict",
            f"The sharing port {sharing.port} is in use by another program: "
            "sharing was not switched on",
            status=409,
        ) from exc
    return await state.db.workers.run_sync(_out, sharing, state)
