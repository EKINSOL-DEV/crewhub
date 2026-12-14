"""What the probe keys may READ (CL-295): an exact table by identity, deny by default.

The role `probe` is four identities. Two of them already have a table of their own, checked
where every route reads its caller (`current_principal`): the builder key (`auth/builder.py`)
and the gate-sync key (`auth/gate_sync.py`). The other two, the team probe and the lane watch,
only ever WRITE their own routes (`probe_writes()` in `auth/deps.py`) and read next to nothing,
but until now their key could call almost every GET route. This is their table of reads, and
any other probe agent an admin creates gets none.

The list is what the probes really call, found in the code and its history (`docs/team.md`, "What a
probe may read"): the bash probe's runtime pass reads `GET /api/agents`; the Python probe and the
lane watch read nothing. The lane watch keeps the three lane-watch reads the server already scopes
to it (`domain/lane_reads.py`). A route is matched by its template, so `{ident}` is one entry.
Every other safe-method request (GET, HEAD, OPTIONS) is 403. What a probe WRITES is a table of
its own, `probe_writes()` in `auth/deps.py`, checked in `scoped_principal`; this one is only asked
for the safe methods.
"""

from functools import cache

from fastapi import Request

from crewhub_loops.api.errors import ApiError

TEAM_PROBE_AGENT = "team-probe"
LANE_WATCH_AGENT = "lane-watch"


# identity -> {(method, route template)}. CL-592.1: each router file declares its own in
# `ACCESS["probe_read"]` as `(method, path, identity)`; `api/declare.py` joins them.
@cache
def probe_read_routes() -> dict[str, frozenset[tuple[str, str]]]:
    from crewhub_loops.api.declare import access_tables

    table: dict[str, set[tuple[str, str]]] = {}
    for method, path, identity in access_tables()["probe_read"]:
        table.setdefault(identity, set()).add((method, path))
    return {identity: frozenset(routes) for identity, routes in table.items()}


def all_probe_reads() -> frozenset[tuple[str, str]]:
    return frozenset(entry for entries in probe_read_routes().values() for entry in entries)


def check_probe_read(request: Request, identity: str) -> None:
    """Refuse (403) every route and method that is not in this identity's table. The identity
    that has no entry (any other probe agent) reads nothing."""
    route = request.scope.get("route")
    template = getattr(route, "path", None) or ""
    if (request.method, template) not in probe_read_routes().get(identity, frozenset()):
        raise ApiError("forbidden", "A probe key reads its own routes only")


def is_probe_bearer(request: Request) -> bool:
    """A bearer token that is a PROBE key other than the builder and gate-sync keys (which have
    their own refusals), found by a plain read: no failure is counted and no `last_used_at` is
    written. The guard asks it of a PUBLIC route, where `current_principal` never runs and
    `GET /api/health` would otherwise hand the key's caller the watchdog details kept for
    signed-in callers: a probe key is answered there as an anonymous caller (CL-295, the outside
    review)."""
    from crewhub_loops.auth.deps import _parse_bearer, auth_service

    header = request.headers.get("authorization")
    token = None if header is None else _parse_bearer(header)
    service = auth_service(request)
    if token is None or service is None:
        return False
    identity = service.keys.lookup(token)
    return identity is not None and identity.role == "probe" and not identity.builder_reader
