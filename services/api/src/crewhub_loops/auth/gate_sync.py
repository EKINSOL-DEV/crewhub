"""The gate-sync key (CL-156): one agent that reads the two gate-slot numbers and nothing else.

A deploy host (no install manifest, no host key) pulls the owner's gate and light-check slot
counts through the local socket (`crewhub-loops gate-sync --deploy`). It must not borrow another
key (the team probe's can also write the team snapshot and its reads would be audited as the
probe): this one is a probe PINNED BY NAME to an exact table, enforced where every route reads
its caller (`current_principal`), deny by default: every route and method that is not in the
table is 403, so a route added tomorrow is closed to it until it is listed here. Nothing is
written by its use but the key's own `last_used_at`. The table and the mounted routes are
checked at boot (`assert_gate_sync_routes`).
"""

from functools import cache

from fastapi import Request

from crewhub_loops.api.errors import ApiError

GATE_SYNC_AGENT = "gate-sync"


# (method, route template) -> the values the route's `{key}` may take: exactly the two numbers
# the owner sets under Settings -> Agents. CL-592.1: declared in `ACCESS["gate_sync_read"]` of the
# features router as `(method, path, (the values))`; `api/declare.py` joins them.
@cache
def gate_sync_read_routes() -> dict[tuple[str, str], frozenset[str]]:
    from crewhub_loops.api.declare import access_tables

    return {
        (method, path): frozenset(keys) for method, path, keys in access_tables()["gate_sync_read"]
    }


def check_gate_sync_read(request: Request) -> None:
    """Refuse (403) everything but the listed reads of the two listed features."""
    route = request.scope.get("route")
    template = getattr(route, "path", None) or ""
    allowed = gate_sync_read_routes().get((request.method, template))
    if allowed is None or str(request.path_params.get("key", "")) not in allowed:
        raise ApiError("forbidden", "The gate-sync key reads the two gate-slot numbers only")


def is_gate_sync_bearer(request: Request) -> bool:
    """A bearer token that is the gate-sync key, found by a plain read: no failure is counted and
    no `last_used_at` is written. The guard asks it of a PUBLIC route, where `current_principal`
    never runs and a handler never asks who is calling."""
    from crewhub_loops.auth.deps import _parse_bearer, auth_service

    header = request.headers.get("authorization")
    token = None if header is None else _parse_bearer(header)
    service = auth_service(request)
    if token is None or service is None:
        return False
    identity = service.keys.lookup(token)
    return identity is not None and identity.id == GATE_SYNC_AGENT
