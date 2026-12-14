"""CL-536 slice 6 (design note §6b step 1): the one-time setup code of a SERVICE install.

POST /api/service/setup-code   the unix socket only: a new code while setup is open (single use,
ten minutes), or 409 `setup_done`

Mounted only with the service profile. The install command (and `crewhub service setup-code`) asks
for it over the API's unix socket, `XS/run/api.sock` (a folder of 0700 under the person's own
account), and prints it on the TERMINAL only. The route refuses every other way in: a request that
did not arrive on the unix socket (told by the socket's own address, which the server sets and a
client cannot) is a 404 as if there were no such route, so the TCP listener and the sharing
listener never answer it. No credential is asked, because there is no account yet; the socket's
folder is the proof. The code is never logged (`setup_token.issue` logs that one was issued,
nothing else) and the answer is `no-store`.
"""

import anyio
from fastapi import APIRouter, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import setup_token
from crewhub_loops.auth.store import SetupClosedError
from crewhub_loops.contracts.service import SetupCodeOut

MOUNT_ORDER = None  # CL-592.1: create_app mounts it under its own condition
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        # CL-536 slice 6: the service's one-time setup code, asked over the UNIX SOCKET
        # by the
        # install command (the handler refuses anything else); the route exists only
        # with the
        # service profile
        ("POST", "/api/service/setup-code"),
    ],
}
router = APIRouter(prefix="/api")


def on_unix_socket(request: Request) -> bool:
    """The request came in on a unix socket: the server's local address is a path (no port)."""
    server = request.scope.get("server")
    return server is not None and len(server) > 1 and server[1] is None


@router.post("/service/setup-code")
async def post_setup_code(request: Request, state: StateDep) -> SetupCodeOut:
    if not state.settings.service_profile or not on_unix_socket(request):
        raise ApiError("not_found", "No such route", status=404)
    try:
        token, expires = await anyio.to_thread.run_sync(
            lambda: setup_token.issue(state.db, ttl_s=setup_token.DESKTOP_TTL_S)
        )
    except SetupClosedError:
        raise ApiError("setup_done", "Setup is already done", status=409) from None
    return SetupCodeOut(code=token, expires_at=expires)
