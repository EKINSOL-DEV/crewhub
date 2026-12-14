"""The desktop app's proof that an answer on its port comes from THE engine it started (CL-321).

The shell gives the engine a secret (32 bytes) and a start id (16 bytes) over a pipe, once, at its
start (`serve --secret-fd 4`, `apps/desktop/sidecar/entry.py`). Before it navigates the window to
the engine's address, the shell sends a fresh random challenge to `POST /api/desktop/proof` and
checks the answer:

    proof = HMAC-SHA256(secret, b"crewhub-proof-v1" || port (2 bytes, big endian)
                                || start id (16 bytes) || challenge (32 bytes))

The route exists ONLY when a secret was given (`configured()`); a server install never has it and
answers 404. It needs no session (the shell has none), is paced, and logs nothing: the challenge,
the proof and the secret are never written anywhere. The secret lives in this module's one
variable, in memory.
"""

import hashlib
import hmac
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.common import Request as RequestModel

SECRET_LEN = 32
START_ID_LEN = 16
CHALLENGE_LEN = 32
LABEL = b"crewhub-proof-v1"
RATE_PER_S = 20  # one global bucket: a check is a few requests per start

_material: tuple[bytes, bytes] | None = None
_bucket_lock = threading.Lock()
_bucket = [float(RATE_PER_S), time.monotonic()]  # tokens, last refill

ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        # CL-321: the desktop shell asks its own engine to prove itself; the route
        # exists only
        # in the desktop sidecar (a server has no such route)
        ("POST", "/api/desktop/proof"),
    ],
}
router = APIRouter(prefix="/api")


def set_material(raw: bytes) -> None:
    """Keep the 48 bytes the shell wrote (secret, then start id); a wrong length is refused."""
    global _material  # noqa: PLW0603 - the one in-memory holder of the secret
    if len(raw) != SECRET_LEN + START_ID_LEN:
        raise ValueError("the secret has the wrong length")
    _material = (bytes(raw[:SECRET_LEN]), bytes(raw[SECRET_LEN:]))


def clear_material() -> None:
    global _material  # noqa: PLW0603
    _material = None


def configured() -> bool:
    return _material is not None


def proof_for(port: int, challenge: bytes) -> bytes:
    if _material is None:
        raise RuntimeError("no secret")
    secret, start_id = _material
    message = LABEL + port.to_bytes(2, "big") + start_id + challenge
    return hmac.new(secret, message, hashlib.sha256).digest()


def _take_token() -> bool:
    with _bucket_lock:
        now = time.monotonic()
        _bucket[0] = min(float(RATE_PER_S), _bucket[0] + (now - _bucket[1]) * RATE_PER_S)
        _bucket[1] = now
        if _bucket[0] < 1.0:
            return False
        _bucket[0] -= 1.0
        return True


class ProofRequest(RequestModel):
    challenge: str = Field(pattern=f"^[0-9a-f]{{{CHALLENGE_LEN * 2}}}$")


@router.post("/desktop/proof")
async def post_proof(body: ProofRequest, request: Request) -> JSONResponse:
    # The material is cleared when the engine is told to stop (`serve.Server.handle_exit`
    # and `shutdown`, before its listener is released): a request whose body arrives after
    # that is refused, so a program that took the freed port cannot relay a challenge to a
    # request that was still open (the outside review, PR 681).
    if _material is None:
        raise ApiError("not_found", "No such route", status=404)
    # CL-347: only the shell, which asks 127.0.0.1:<port>, is ever answered. A request that
    # came by another name (the Tailscale name the owner shares the app under) is
    # refused BEFORE it takes a token: the 20-per-second bucket is the shell's, and a device
    # on the tailnet must not be able to empty it.
    port = int(request.app.state.chl.settings.port)
    if (request.headers.get("host") or "").strip().lower() not in (
        f"127.0.0.1:{port}",
        f"localhost:{port}",
    ):
        raise ApiError("not_found", "No such route", status=404)
    if not _take_token():
        raise ApiError("too_many_attempts", "Too many requests, try again shortly", status=429)
    proof = proof_for(port, bytes.fromhex(body.challenge))
    return JSONResponse({"proof": proof.hex()})
