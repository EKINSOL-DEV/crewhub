"""CL-592.1: what a router file declares next to its `router`, and what is derived from it.

  * `MOUNT_ORDER`: where `create_app` mounts it (None = mounted by `create_app` under its own
    condition). The order is FastAPI's match order, so it is written down, not alphabetical.
  * `AUDIT`: the audit actions its writes record, each with the evidence keys it may hold.
  * `AUDIT_DELEGATED`: audit actions whose evidence is the shared delegated-write keys.
  * `ACCESS`: the routes of this router that a key class other than the person's own session may
    call, by kind (`ACCESS_KINDS`).
  * `BOUNDARY_EXEMPT`: the write routes of this router that the agent write boundary does not judge,
    by reason (`write_boundary.EXEMPT_REASONS`).

A router file without `MOUNT_ORDER`, two with the same number, or an action declared twice is a
refusal at the first use (the boot), as an unclassified write is.
"""

import pkgutil
from functools import cache
from importlib import import_module
from types import ModuleType
from typing import Any

from crewhub_loops.api import routers as routers_package

DELEGATED_KEYS = frozenset({"messageId", "author", "payloadHash", "revision", "changed"})


def router_files() -> list[tuple[str, ModuleType]]:
    """Every module of `api/routers`, each with its `MOUNT_ORDER` declared."""
    found: list[tuple[str, ModuleType]] = []
    for info in sorted(pkgutil.iter_modules(routers_package.__path__), key=lambda i: i.name):
        module = import_module(f"{routers_package.__name__}.{info.name}")
        assert hasattr(module, "MOUNT_ORDER"), f"routers/{info.name}.py has no MOUNT_ORDER"
        found.append((info.name, module))
    return found


def router_modules() -> tuple[str, ...]:
    """The routers `load_routers` mounts, by `MOUNT_ORDER`."""
    mounted = sorted(
        (module.MOUNT_ORDER, name)
        for name, module in router_files()
        if module.MOUNT_ORDER is not None
    )
    orders = [order for order, _ in mounted]
    assert len(set(orders)) == len(orders), "two routers declare the same MOUNT_ORDER"
    return tuple(name for _, name in mounted)


def audit_registry() -> dict[str, frozenset[str]]:
    """The audit actions of all router files, each with the evidence keys it may hold."""
    table: dict[str, frozenset[str]] = {}
    for name, module in router_files():
        own = getattr(module, "AUDIT", {})
        shared = tuple(getattr(module, "AUDIT_DELEGATED", ()))
        both = sorted(set(own) & set(shared))
        assert not both, f"audit actions in both AUDIT and AUDIT_DELEGATED of {name}: {both}"
        assert len(set(shared)) == len(shared), f"AUDIT_DELEGATED of {name} names an action twice"
        declared = {action: frozenset(keys) for action, keys in own.items()}
        declared.update(dict.fromkeys(shared, DELEGATED_KEYS))
        for action, keys in declared.items():
            assert action not in table, f"audit action {action!r} is declared twice ({name})"
            table[action] = keys
    return table


def boundary_exempt() -> dict[str, tuple[tuple[str, str], ...]]:
    """The exempt write routes of all router files, by reason. A reason that is not in
    `EXEMPT_REASONS`, a route declared twice, and a route that is not a route of the declaring
    file's own `router` are refusals (the boot stops)."""
    from crewhub_loops.auth.write_boundary import EXEMPT_REASONS

    joined: dict[str, list[tuple[str, str]]] = {}
    seen: dict[tuple[str, str], str] = {}
    for name, module in router_files():
        own = getattr(module, "BOUNDARY_EXEMPT", {})
        mounted = {
            (method, route.path)
            for route in module.router.routes
            for method in getattr(route, "methods", None) or ()
        }
        for reason, routes in own.items():
            assert reason in EXEMPT_REASONS, f"{name}: unknown boundary reason {reason!r}"
            for method, path in routes:
                key = (method, path)
                assert key in mounted, f"{name}: BOUNDARY_EXEMPT names {method} {path}, not its own"
                assert key not in seen, (
                    f"{method} {path} is declared exempt twice ({seen[key]}, {name})"
                )
                seen[key] = name
                joined.setdefault(reason, []).append(key)
    return {reason: tuple(routes) for reason, routes in joined.items()}


# The kinds of `ACCESS`: the central tables of `api/security.py` that are derived from them. The
# vetoes (never-prefixes, the write-boundary patterns) stay central.
ACCESS_KINDS = (
    "public",
    "public_never_resolved",
    "host",
    "pairing",
    "deploy_operator",
    "builder_read",
    "builder_run",
    "viewer_read",
    "probe_read",
    "gate_sync_read",
    "login_read",
    "probe_write",
    "lane_watch_write",
    # CL-853 S3: the ONLY routes a restricted person (an Intake requester) reaches, by exact
    # method and template (`auth/deps.py` `restricted_routes`); all else is refused before it runs
    "restricted",
)
# These carry a value after the route: how the builder finds the project of a read, the identity of
# a probe, the values a gate-sync route's `{key}` may take. Everything else is `(method, path)`.
VALUED_ACCESS_KINDS = frozenset(
    {"builder_read", "builder_run", "probe_read", "gate_sync_read", "lane_watch_write"}
)
# The value is part of the identity of an entry here: the same route may be opened to two probes.
VALUE_KEYED_ACCESS_KINDS = frozenset({"probe_read"})


def declaring_modules() -> list[tuple[str, ModuleType]]:
    """The router files, and the modules outside `api/routers` that own a router of their own."""
    from crewhub_loops import desktop_proof

    return [*router_files(), ("desktop_proof", desktop_proof)]


@cache
def access_tables() -> dict[str, tuple[tuple[Any, ...], ...]]:
    """The `ACCESS` routes of every declaring module, by kind. An unknown kind, a route declared
    twice in one kind, and a route that is not a route of the declaring module's own `router`
    are refusals (the boot stops)."""
    joined: dict[str, list[tuple[Any, ...]]] = {kind: [] for kind in ACCESS_KINDS}
    seen: dict[tuple[Any, ...], str] = {}
    for name, module in declaring_modules():
        mounted = {
            (method, route.path)
            for route in module.router.routes
            for method in getattr(route, "methods", None) or ()
        }
        for kind, routes in getattr(module, "ACCESS", {}).items():
            assert kind in ACCESS_KINDS, f"{name}: unknown access kind {kind!r}"
            for entry in routes:
                width = 3 if kind in VALUED_ACCESS_KINDS else 2
                assert len(entry) == width, (
                    f"{name}: ACCESS {kind} entry {entry!r} is not {width} long"
                )
                method, path = entry[0], entry[1]
                assert (method, path) in mounted, (
                    f"{name}: ACCESS {kind} names {method} {path}, not its own"
                )
                key = (kind, *(entry if kind in VALUE_KEYED_ACCESS_KINDS else entry[:2]))
                assert key not in seen, f"{method} {path} is declared {kind} twice"
                seen[key] = name
                joined[kind].append(tuple(entry))
    return {kind: tuple(routes) for kind, routes in joined.items()}
