"""CL-852 (S1): the registry. A registration is validated whole, the registry is replaced whole.

`Registry.publish(registrations)` checks EVERY implementation of EVERY feature first and swaps the
live table only when all of them pass (pluggy 1.7's rule: a feature's set is all or nothing; and
the analysis's "publish the complete validated registry atomically"). A refused publish leaves the
previous table live. Implementations are ordered once, here, by one total key, so the order never
depends on the order of registration or on folder order:

    (phase, feature rank, priority class, feature id, function name)

`rank` is the depth of a feature in the `requires` graph. The CALLER supplies it (the plugin
loader walks the manifests' graph once, and refuses a cycle there): this registry has no graph
walker of its own, so there is one order and one cycle message.
"""

import dis
import functools
import inspect
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from crewhub_loops.hooks.commands import COMMAND_NAMES, Capabilities
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.jobs import (
    CORE_JOB_MIN_SECONDS,
    JOB_MAX_SECONDS,
    JOB_MIN_SECONDS,
    Job,
    check_job,
)
from crewhub_loops.hooks.spec import MARK, HookSpec, ImplMark, Priority, spec_key

# What an SDK 1 plugin declares that is not a callable of a hook, named after the SDK 2 spec it
# becomes: its `ctx.on_unload` undos. Timers are jobs (`Table.jobs`), routes are `Table.routes`.
DECLARATION_SPEC: dict[str, str | None] = {"on_unload": "on_unload"}
DECLARATION_KINDS = frozenset(DECLARATION_SPEC)

# CL-858: what the hook API says it is NOT. A route is a FastAPI route of the plugin's own guarded
# router: the web framework calls it with a request, the dispatcher never does, so a hook for it
# would be one nothing dispatches. Routes are listed as `routes` in `describe_installed()` instead.
NOT_HOOKS: tuple[tuple[str, str], ...] = (
    (
        "route",
        "a route is a FastAPI route of the plugin's guarded router, called by the web framework,"
        " never by the dispatcher; an installation lists the routes its plugins mount"
        " in its own report",
    ),
)


@dataclass(frozen=True)
class Declaration:
    """Something a feature already contributes that is not a callable of a hook: an SDK 1 plugin's
    undo, written down for observation. Plain data; nothing here is ever called."""

    kind: str  # one of DECLARATION_KINDS
    name: str  # unique within the feature and kind


@dataclass(frozen=True)
class Route:
    """One route a feature mounts, by method and path INSIDE the plugin (`/projects/{slug}/repo`).
    An inventory for operations and the generated docs, never a hook and never checked for
    uniqueness (the web framework allows a route twice). Plain data."""

    method: str
    path: str


@dataclass(frozen=True)
class Registration:
    """What one feature registers. `core=True` is for the core's own registrations (always on, and
    the only ones that may hold a wrapper); no loader of a plugin sets it. `rank` is the feature's
    depth in the dependency graph, given by the caller."""

    feature_id: str
    impls: tuple[Callable[..., object], ...] = ()
    rank: int = 0
    core: bool = False
    declared: tuple[Declaration, ...] = ()
    routes: tuple[Route, ...] = ()  # CL-858: the routes this feature mounts (not hooks: NOT_HOOKS)
    commands: tuple[str, ...] = ()  # the commands of `hooks.commands` this feature may ask for
    # the host tasks `host_task.ask` may ask for. For an SDK 2 plugin the loader (step 13) must pass
    # EXACTLY `manifest.host_tasks`, and the commands from the manifest too, so the list a plugin
    # was reviewed with is the list it can reach; the feature ID is the plugin ID.
    host_tasks: tuple[str, ...] = ()
    jobs: tuple[Job, ...] = ()  # S6: the timers this feature wants (observed, never started here)


@dataclass(frozen=True)
class JobEntry:
    """One job of the live table. The start list of the scheduler is these, in order."""

    feature_id: str
    id: str
    cadence: int
    budget: int | None
    handler: Callable[[], object] = field(repr=False, compare=False)


@dataclass(frozen=True)
class Impl:
    spec: str
    feature_id: str
    name: str
    fn: Callable[..., object] = field(repr=False, compare=False)
    params: frozenset[str]
    priority: Priority
    phase: int
    wrapper: bool
    core: bool
    rank: int


@dataclass(frozen=True)
class Table:
    """The live, immutable registry: implementations by hook, already in dispatch order."""

    impls: Mapping[str, tuple[Impl, ...]] = field(default_factory=lambda: MappingProxyType({}))
    declared: tuple[tuple[str, Declaration], ...] = ()  # (feature ID, declaration), sorted
    routes: tuple[tuple[str, Route], ...] = ()  # (feature ID, route), sorted
    capabilities: Mapping[str, Capabilities] = field(
        default_factory=lambda: MappingProxyType({})
    )  # only the features that declared a command
    # S6: by (rank, feature ID, job ID): the start list. The loader starts SDK 1 timers by plugin
    # and registration order; this order is deliberately not that one (the comparison is of the
    # set), and the scheduler of step 16 decides its own.
    jobs: tuple[JobEntry, ...] = ()


def check_routes(feature_id: str, routes: tuple[Route, ...]) -> tuple[Route, ...]:
    """A feature's routes as a tuple of `Route`, each with a method and a path that are text.
    The registry applies it at publication (strict, for an SDK 2 feature); the loader applies it
    to an SDK 1 plugin's routes where a refusal must not stop a start that worked before."""
    if not isinstance(routes, tuple) or not all(
        isinstance(r, Route)
        and isinstance(r.method, str)
        and isinstance(r.path, str)
        and r.method
        and r.path
        for r in routes
    ):
        raise HookRegistrationError(f"feature {feature_id}: routes are a tuple of routes")
    return routes


def _sort_key(i: Impl) -> tuple[int, int, int, str, str]:
    return (i.phase, i.rank, int(i.priority), i.feature_id, i.name)


class Registry:
    def __init__(self, specs: Iterable[HookSpec]) -> None:
        self._specs: dict[str, HookSpec] = {}
        for spec in specs:
            if spec.name in self._specs:
                raise HookRegistrationError(f"hook {spec.name}: declared twice")
            self._specs[spec.name] = spec
        self._table = Table()

    @property
    def table(self) -> Table:
        return self._table

    def spec(self, name: str) -> HookSpec | None:
        return self._specs.get(name)

    def publish(self, registrations: Iterable[Registration]) -> Table:
        """Validate all, then replace the live table. Raises `HookRegistrationError` and changes
        nothing when anything is wrong."""
        regs = tuple(registrations)
        built: dict[str, list[Impl]] = {}
        declared: list[tuple[str, Declaration]] = []
        routes: list[tuple[str, Route]] = []
        capabilities: dict[str, Capabilities] = {}
        jobs: list[tuple[int, JobEntry]] = []
        features: set[str] = set()
        for reg in regs:
            try:
                if not reg.feature_id:
                    raise HookRegistrationError("a registration has a feature id")
                if reg.feature_id in features:
                    raise HookRegistrationError(f"feature {reg.feature_id}: registered twice")
                features.add(reg.feature_id)
                if type(reg.core) is not bool:  # "false" is truthy: only a real bool counts
                    raise HookRegistrationError(f"feature {reg.feature_id}: core is True or False")
                if type(reg.rank) is not int or reg.rank < 0:
                    raise HookRegistrationError(f"feature {reg.feature_id}: the rank is 0 or more")
                routes.extend((reg.feature_id, r) for r in check_routes(reg.feature_id, reg.routes))
                declared.extend((reg.feature_id, d) for d in _declarations(reg))
                caps = check_capabilities(reg.feature_id, reg.commands, reg.host_tasks)
                if caps.commands:
                    capabilities[reg.feature_id] = caps
                job_ids: set[str] = set()
                for job in reg.jobs:
                    check_job(reg.feature_id, job, core=reg.core is True)
                    if job.id in job_ids:
                        raise HookRegistrationError(
                            f"feature {reg.feature_id}: job {job.id!r} twice"
                        )
                    job_ids.add(job.id)
                    jobs.append(
                        (
                            reg.rank,
                            JobEntry(reg.feature_id, job.id, job.cadence, job.budget, job.handler),
                        )
                    )
                seen: set[tuple[str, str]] = set()
                for fn in reg.impls:
                    impl = self._impl(reg, fn, reg.rank)
                    if (impl.spec, impl.name) in seen:
                        raise HookRegistrationError(
                            f"feature {reg.feature_id}, hook {impl.spec}: {impl.name} twice"
                        )
                    seen.add((impl.spec, impl.name))
                    built.setdefault(impl.spec, []).append(impl)
            except HookRegistrationError as exc:
                exc.feature_id = exc.feature_id or reg.feature_id
                raise
        table = Table(  # read-only: a consumer cannot edit what was validated
            impls=MappingProxyType(
                {k: tuple(sorted(v, key=_sort_key)) for k, v in sorted(built.items())}
            ),
            declared=tuple(sorted(declared, key=lambda p: (p[0], p[1].kind, p[1].name))),
            routes=tuple(sorted(routes, key=lambda p: (p[0], p[1].method, p[1].path))),
            capabilities=MappingProxyType(dict(sorted(capabilities.items()))),
            jobs=tuple(e for _, e in sorted(jobs, key=lambda p: (p[0], p[1].feature_id, p[1].id))),
        )
        self._table = table  # one reference swap: a reader sees the old table or the new one
        return table

    def _impl(self, reg: Registration, fn: Callable[..., object], rank: int) -> Impl:
        who = f"feature {reg.feature_id}"
        mark = getattr(fn, MARK, None)
        if not isinstance(mark, ImplMark):
            raise HookRegistrationError(f"{who}: {_name(fn)} is not marked with @hookimpl")
        key = spec_key(mark)
        spec = None if key is None else self._specs.get(key)
        if spec is None:
            raise HookRegistrationError(f"{who}: there is no hook named {mark.spec!r}")
        where = f"{who}, hook {spec.name}"
        if _is_async(fn):
            raise HookRegistrationError(f"{where}: an implementation is synchronous, not async")
        is_generator = inspect.isgeneratorfunction(fn)
        if mark.wrapper:
            if not reg.core:
                raise HookRegistrationError(f"{where}: only the core's own registration may wrap")
            if not is_generator or _yields(fn) != 1:
                raise HookRegistrationError(f"{where}: a wrapper is a generator with one yield")
        elif is_generator:
            raise HookRegistrationError(f"{where}: a generator is only for a wrapper")
        if not isinstance(mark.priority, Priority):
            raise HookRegistrationError(f"{where}: the priority is tryfirst, normal or trylast")
        if type(mark.phase) is not int:
            raise HookRegistrationError(f"{where}: the phase is a whole number")
        if spec.reverse and (mark.wrapper or mark.phase != 0):
            raise HookRegistrationError(f"{where}: this hook has no phase and no wrapper")
        if mark.phase != 0 and not reg.core:
            raise HookRegistrationError(f"{where}: only the core's own registration sets a phase")
        return Impl(
            spec=spec.name,
            feature_id=reg.feature_id,
            name=_name(fn),
            fn=fn,
            params=_params(where, fn, spec),
            priority=mark.priority,
            phase=mark.phase,
            wrapper=mark.wrapper,
            core=reg.core,
            rank=rank,
        )

    def describe_api(self) -> dict[str, Any]:
        """THE HOOK API as plain, sorted data: the input of the generated docs of a later step. It
        depends on code only, never on what was loaded: the specs (with a status word, `called` or
        `declared_only`, never the internal call site), the closed command names and the job
        limits, and what is NOT a hook (`not_hooks`: the route). The dispatcher adds the event
        declarations and the version (`Dispatcher.describe_api`)."""
        return {
            "specs": [
                {
                    "name": s.name,
                    "kind": s.kind.value,
                    "args": list(s.args),
                    "result": None if s.result is None else s.result.__name__,
                    "firstresult": s.firstresult,
                    "scope": s.scope.value,
                    "reverse": s.reverse,
                    "status": "declared_only" if s.declared_only else "called",
                    "doc": s.doc,
                }
                for s in sorted(self._specs.values(), key=lambda s: s.name)
            ],
            "commands": sorted(COMMAND_NAMES),
            "not_hooks": [{"name": n, "why": why} for n, why in NOT_HOOKS],
            "job_limits": {
                "min": JOB_MIN_SECONDS,
                "core_min": CORE_JOB_MIN_SECONDS,
                "max": JOB_MAX_SECONDS,
            },
        }

    def describe_installed(self) -> dict[str, Any]:
        """What THIS installation registered, as plain, sorted data (for the observation and for
        operations; it changes with every plugin installed). `routes` is the inventory of what
        every plugin mounts (routes are not hooks); `declared` holds only the SDK 1 undos."""
        return {
            "impls": [
                {
                    "spec": i.spec,
                    "feature": i.feature_id,
                    "name": i.name,
                    "priority": i.priority.name.lower(),
                    "phase": i.phase,
                    "rank": i.rank,
                    "wrapper": i.wrapper,
                    "core": i.core,
                }
                for impls in self._table.impls.values()
                for i in impls
            ],
            "declared": [
                {
                    "feature": fid,
                    "kind": d.kind,
                    "name": d.name,
                    "spec": DECLARATION_SPEC.get(d.kind),
                }
                for fid, d in self._table.declared
            ],
            "routes": [
                {"feature": fid, "method": r.method, "path": r.path}
                for fid, r in self._table.routes
            ],
            "jobs": [
                {
                    "feature": e.feature_id,
                    "id": e.id,
                    "cadence": e.cadence,
                    "budget": e.budget,
                }
                for e in self._table.jobs
            ],
            "capabilities": [
                {
                    "feature": fid,
                    "commands": sorted(c.commands),
                    "host_tasks": sorted(c.host_tasks),
                }
                for fid, c in self._table.capabilities.items()
            ],
        }


def check_pending(specs: Iterable[HookSpec]) -> list[str]:
    """The boot check: the names of the specs that have neither a known call site (`caller`) nor
    `declared_only`, or both. Empty is a healthy registry. A hook nobody calls and nobody marked as
    waiting is a mistake a builder would really make."""
    return sorted(s.name for s in specs if bool(s.caller) == s.declared_only)


def _name(fn: Callable[..., object]) -> str:
    module = getattr(fn, "__module__", None) or ""
    return f"{module}.{getattr(fn, '__qualname__', None) or getattr(fn, '__name__', '?')}"


def _is_async(fn: Callable[..., object]) -> bool:
    """A coroutine function, an async generator, a `functools.partial` of one, or an object whose
    `__call__` is one."""
    while isinstance(fn, functools.partial):
        fn = fn.func
    call = getattr(fn, "__call__", None)  # noqa: B004 - the callable object's own method
    return any(inspect.iscoroutinefunction(f) or inspect.isasyncgenfunction(f) for f in (fn, call))


def _yields(fn: Callable[..., object]) -> int:
    """How many `yield` instructions the function holds: a wrapper has exactly one."""
    return sum(1 for ins in dis.get_instructions(fn) if ins.opname == "YIELD_VALUE")


def _params(where: str, fn: Callable[..., object], spec: HookSpec) -> frozenset[str]:
    """The keyword names the implementation takes: a subset of the hook's arguments."""
    names: set[str] = set()
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        raise HookRegistrationError(f"{where}: the signature cannot be read") from None
    for p in signature.parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD, p.POSITIONAL_ONLY):
            raise HookRegistrationError(f"{where}: take named arguments only ({p.name})")
        if p.name not in spec.args:
            raise HookRegistrationError(f"{where}: {p.name!r} is not an argument of the hook")
        names.add(p.name)
    return frozenset(names)


def check_capabilities(
    feature_id: str, commands: tuple[str, ...], host_tasks: tuple[str, ...]
) -> Capabilities:
    """THE rule for what a feature declares it may ask the core for, in ONE place (the registry
    applies it at publication, and the plugin loader applies it to a manifest, so the two never
    drift): tuples of unique names, the commands from the closed table, host tasks only with
    `host_task.ask` and that command only with host tasks. A task's own name is checked against
    the core's list by the plugin loader, and again when the command runs."""
    where = f"feature {feature_id}"
    for label, names in (("commands", commands), ("host_tasks", host_tasks)):
        if not isinstance(names, tuple) or not all(isinstance(n, str) and n for n in names):
            raise HookRegistrationError(f"{where}: {label} is a tuple of names")
        if len(set(names)) != len(names):
            raise HookRegistrationError(f"{where}: {label} names one twice")
    unknown = sorted(set(commands) - COMMAND_NAMES)
    if unknown:
        raise HookRegistrationError(f"{where}: no such command {unknown[0]!r}")
    if host_tasks and "host_task.ask" not in commands:
        raise HookRegistrationError(f"{where}: host_tasks need the command host_task.ask")
    if "host_task.ask" in commands and not host_tasks:
        raise HookRegistrationError(f"{where}: host_task.ask needs the host tasks it may ask")
    return Capabilities(frozenset(commands), frozenset(host_tasks))


def _declarations(reg: Registration) -> tuple[Declaration, ...]:
    seen: set[tuple[str, str]] = set()
    for d in reg.declared:
        if d.kind not in DECLARATION_KINDS:
            raise HookRegistrationError(f"feature {reg.feature_id}: {d.kind!r} is not declarable")
        if (d.kind, d.name) in seen:
            raise HookRegistrationError(f"feature {reg.feature_id}: {d.kind} {d.name} twice")
        seen.add((d.kind, d.name))
    return reg.declared


__all__ = [
    "Declaration",
    "Impl",
    "JobEntry",
    "Registration",
    "Registry",
    "Route",
    "Table",
    "check_capabilities",
    "check_pending",
    "check_routes",
]
