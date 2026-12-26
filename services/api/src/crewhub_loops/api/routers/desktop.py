"""The desktop app's background jobs (CL-297 S8).

    GET /api/desktop/jobs   A  the three jobs' state in fixed words (never a pid, a path, a log line
    or a key)
    GET /api/desktop/command   A  which `crewhub` command answers (CL-332)
    POST /api/desktop/command/replace   O  the owner's yes: replace a DEAD wrapper there

A is a human admin. The window of the app has NO capability of its own: the status page is an
ordinary page of the web app, signed in as the owner, and it
reads this route like every other page reads its route. The route reads `jobs-status.json` of the
app's data folder (the sidecar's `CHL_JOBS_STATUS_FILE`)
and nothing else; on an API that is not the desktop app's it answers `not_desktop`. Besides the
jobs it carries one fixed word, `updater` (`on`, `off`, `unknown`): the shell's own fact whether
this build has an update key (the sidecar's `--updater`, CL-297 S9c).
"""

from pathlib import Path
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import still
from crewhub_loops.auth.deps import Principal, require_admin, require_human
from crewhub_loops.contracts.desktop import CommandOut, CommandReplaceIn, JobsResponse
from crewhub_loops.domain import desktop_command, desktop_jobs, service_command
from crewhub_loops.domain.agent_access import require_owner

MOUNT_ORDER = 50  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")
AdminDep = Annotated[Principal, Depends(require_admin)]


@router.get("/desktop/jobs")
async def get_jobs(principal: AdminDep, state: StateDep) -> JobsResponse:
    if state.settings.service_profile and principal.via != "session":
        raise ApiError(
            "forbidden", "Only a signed-in session may do this", status=403
        )  # CL-536: the table says an admin SESSION
    view = await anyio.to_thread.run_sync(desktop_jobs.jobs_view, state.settings.jobs_status_file)
    return view.model_copy(update={"updater": state.settings.desktop_updater})


@router.get("/desktop/command")
async def get_command(principal: AdminDep, state: StateDep) -> CommandOut:
    if (
        state.settings.service_profile
    ):  # CL-536 §6a: local only (the sharing listener closes it), the owner's session
        await _service_owner(principal, state)
        return await anyio.to_thread.run_sync(
            service_command.view, Path.home(), state.settings.service_dir
        )
    return await anyio.to_thread.run_sync(
        desktop_command.command_view, state.settings.command_status_file
    )


@router.post("/desktop/command/replace")
async def post_command_replace(
    request: Request,
    body: CommandReplaceIn,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> CommandOut:
    """CL-332: the owner's signed-in session only, an Origin is mandatory. Replaces a dead
    wrapper the app showed, nothing else (the program checks it again)."""
    service = state.settings.service_profile
    if not service and (
        state.settings.command_tool == Path() or state.settings.command_status_file == Path()
    ):
        raise ApiError("not_desktop", "This is not the desktop app", status=404)
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    if "origin" not in request.headers:
        raise ApiError("origin_forbidden", "An Origin is required", status=403)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
    await state.db.workers.run_sync(still.last_look, state.db)  # it changes a file, no row
    if service:
        return await anyio.to_thread.run_sync(
            service_command.replace_dead_wrapper,
            Path.home(),
            state.settings.service_dir,
            body.fingerprint,
        )
    try:
        return await anyio.to_thread.run_sync(
            desktop_command.replace_dead_wrapper,
            state.settings.command_tool,
            state.settings.command_status_file,
            body.fingerprint,
        )
    except desktop_command.ReplaceFailedError as exc:
        raise ApiError(
            "replace_failed",
            f"The app's own program did not answer ({exc}). Nothing is known about the file.",
            status=502,
        ) from None


async def _service_owner(principal: Principal, state: StateDep) -> None:
    """The service profile's rule for a kept local route: the owner's signed-in session (a person),
    never a key."""
    if principal.via != "session":
        raise ApiError("forbidden", "Only the owner's signed-in session may do this", status=403)
    await anyio.to_thread.run_sync(
        require_owner, state.db, principal.id, state.settings.owner_user_id
    )
