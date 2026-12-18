"""CL-852 (S1): the dispatcher. One `Session` is one unit of work (one transaction, one request):
the effective features of a project are resolved once and kept on it.

What a call does, in order:

1. find the hook, check the keyword arguments are exactly the hook's;
2. take the live table once (a publish during the call does not change it);
3. FILTER before any invocation, wrappers included: only the core's own implementations and the
   features the project has effective take part (an installation hook is not filtered by project);
4. in `observe` mode (the default) record who would be called and call nothing;
5. in `execute` mode run the wrappers around the implementations, by the failure policy of the
   hook's kind (`spec.py`).

Fail closed: a project whose effective features cannot be read is an error (`execute`) or an
unrecorded call (`observe`), never "everyone is enabled". Implementations are synchronous; the
dispatcher is called inside the thread that owns the transaction.
"""

import logging
from collections.abc import Callable, Collection, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from crewhub_loops.hooks.errors import HookError, classify
from crewhub_loops.hooks.observe import FailureRecord, Observation
from crewhub_loops.hooks.registry import Impl, Registry
from crewhub_loops.hooks.spec import HookSpec, Kind, Mode, Scope

log = logging.getLogger(__name__)

Enablement = Callable[[str], Collection[str]]  # project id -> its effective feature ids


class WorkUnit(Protocol):
    """What the caller's transaction offers an isolated hook: a savepoint that rolls back on an
    exception, and a copy and restore of the in-memory bookkeeping that a savepoint does not
    cover (a transaction's counters and queues)."""

    def savepoint(self) -> AbstractContextManager[object]: ...

    def snapshot(self) -> object: ...

    def restore(self, snapshot: object) -> None: ...


@dataclass(frozen=True)
class Failure:
    spec: str
    feature_id: str
    kind: str  # "refusal" or "crash"
    error: str  # the exception class name


@dataclass(frozen=True)
class Outcome:
    """`values` are the non-None results in dispatch order (one at most for `firstresult`);
    `called` the feature IDs that ran; `failures` what an isolated or collected hook lost.
    An observed call has `observed=True` and nothing else."""

    values: tuple[object, ...] = ()
    called: tuple[str, ...] = ()
    failures: tuple[Failure, ...] = ()
    observed: bool = False

    @property
    def degraded(self) -> bool:
        return bool(self.failures)


class Dispatcher:
    def __init__(
        self,
        registry: Registry,
        enablement: Enablement,
        observation: Observation | None = None,
    ) -> None:
        self.registry = registry
        self.enablement = enablement
        self.observation = observation
        self._modes: dict[str, Mode] = {}

    def mode(self, spec: str) -> Mode:
        return self._modes.get(spec, Mode.OBSERVE)

    def set_mode(self, spec: str, mode: Mode) -> None:
        if self.registry.spec(spec) is None:
            raise HookError(f"there is no hook named {spec!r}")
        self._modes[spec] = mode

    def session(self, unit: WorkUnit | None = None) -> "Session":
        return Session(self, unit)


class Session:
    def __init__(self, dispatcher: Dispatcher, unit: WorkUnit | None) -> None:
        self._d = dispatcher
        self._unit = unit
        self._effective: dict[str, frozenset[str]] = {}

    def effective(self, project_id: str) -> frozenset[str]:
        """The project's effective features, resolved once per session."""
        found = self._effective.get(project_id)
        if found is None:
            found = self._effective[project_id] = frozenset(self._d.enablement(project_id))
        return found

    def call(self, spec_name: str, *, project_id: str | None = None, **kwargs: Any) -> Outcome:
        d = self._d
        spec = d.registry.spec(spec_name)
        if spec is None:
            raise HookError(f"there is no hook named {spec_name!r}")
        if set(kwargs) != set(spec.args):
            raise HookError(f"hook {spec.name}: a call passes exactly {list(spec.args)}")
        if spec.scope is Scope.PROJECT and not project_id:
            raise HookError(f"hook {spec.name}: a project hook is called for a project")
        impls = d.registry.table.impls.get(spec.name, ())  # the table is read once
        if not impls:
            return Outcome()
        mode = d.mode(spec.name)
        try:
            chosen = self._filter(spec, impls, project_id)
        except Exception as exc:
            if mode is Mode.OBSERVE:
                self._noted_error()
                return Outcome(observed=True)
            raise HookError(f"hook {spec.name}: the project's features could not be read") from exc
        if mode is Mode.OBSERVE:
            self._observe(spec, chosen, project_id)
            return Outcome(observed=True)
        if spec.kind is Kind.DEFERRED:
            raise HookError(f"hook {spec.name}: deferred work is not run by this dispatcher")
        return self._execute(spec, chosen, project_id, kwargs)

    # ---- filter and observe ------------------------------------------------------------------

    def _filter(
        self, spec: HookSpec, impls: tuple[Impl, ...], project_id: str | None
    ) -> list[Impl]:
        if spec.scope is Scope.INSTALLATION or project_id is None:
            return list(impls)
        on = self.effective(project_id)
        return [i for i in impls if i.core or i.feature_id in on]

    def _observe(self, spec: HookSpec, chosen: list[Impl], project_id: str | None) -> None:
        obs = self._d.observation
        if obs is None:
            return
        try:
            for i in chosen:
                if not i.wrapper:
                    obs.would_call(spec.name, i.feature_id, project_id)
        except Exception:  # noqa: BLE001 - recording never disturbs the caller
            self._noted_error()

    def _noted_error(self) -> None:
        try:
            if self._d.observation is not None:
                self._d.observation.error()
        except Exception:  # noqa: BLE001
            log.warning("hooks: the observation record failed")

    # ---- execute -----------------------------------------------------------------------------

    def _execute(
        self, spec: HookSpec, chosen: list[Impl], project_id: str | None, kwargs: dict[str, Any]
    ) -> Outcome:
        wrappers = [i for i in chosen if i.wrapper]
        impls = [i for i in chosen if not i.wrapper]
        if spec.kind is Kind.ISOLATE and self._unit is None:
            raise HookError(f"hook {spec.name}: an isolated hook is called inside a unit of work")
        started: list[Generator[None, Outcome]] = []
        try:
            for w in wrappers:  # the first in order is the outermost
                gen = w.fn(**_pick(w, kwargs))
                if not isinstance(gen, Generator):
                    raise HookError(f"hook {spec.name}: a wrapper is a generator")
                try:
                    next(gen)
                except StopIteration:
                    raise HookError(f"hook {spec.name}: a wrapper yields once") from None
                started.append(gen)
            outcome = self._body(spec, impls, project_id, kwargs)
        except BaseException as exc:
            for gen in reversed(started):
                _finish_with_error(spec, gen, exc)
            raise
        for gen in reversed(started):
            _finish(spec, gen, outcome)
        return outcome

    def _body(
        self, spec: HookSpec, impls: list[Impl], project_id: str | None, kwargs: dict[str, Any]
    ) -> Outcome:
        values: list[object] = []
        called: list[str] = []
        failures: list[Failure] = []
        for impl in impls:
            if spec.kind is Kind.VETO:
                result = self._run(spec, impl, kwargs)  # any exception reaches the caller as it is
            else:
                result, failure = self._run_guarded(spec, impl, project_id, kwargs)
                if failure is not None:
                    failures.append(failure)
                    continue
            called.append(impl.feature_id)
            if result is not None:
                values.append(result)
                if spec.firstresult:
                    break
        return Outcome(tuple(values), tuple(called), tuple(failures))

    def _run(self, spec: HookSpec, impl: Impl, kwargs: dict[str, Any]) -> object:
        result = impl.fn(**_pick(impl, kwargs))
        if result is not None and spec.result is not None and not isinstance(result, spec.result):
            raise HookError(
                f"hook {spec.name}: {impl.feature_id} returned a {type(result).__name__}"
            )
        return result

    def _run_guarded(
        self, spec: HookSpec, impl: Impl, project_id: str | None, kwargs: dict[str, Any]
    ) -> tuple[object, Failure | None]:
        unit = self._unit
        try:
            if spec.kind is Kind.ISOLATE:
                assert unit is not None  # checked in `_execute`
                snap = unit.snapshot()
                try:
                    with unit.savepoint():
                        return self._run(spec, impl, kwargs), None
                except Exception:
                    unit.restore(snap)  # if THIS fails the unit is unknown: it propagates
                    raise
            return self._run(spec, impl, kwargs), None
        except Exception as exc:  # noqa: BLE001 - isolated by the hook's kind
            kind = classify(exc)
            name = type(exc).__name__
            self._record_failure(FailureRecord(spec.name, impl.feature_id, project_id, kind, name))
            return None, Failure(spec.name, impl.feature_id, kind, name)

    def _record_failure(self, record: FailureRecord) -> None:
        try:
            if self._d.observation is not None:
                self._d.observation.failure(record)
        except Exception:  # noqa: BLE001
            self._noted_error()


def _pick(impl: Impl, kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if k in impl.params}


def _finish(spec: HookSpec, gen: Generator[None, Outcome], outcome: Outcome) -> None:
    """End a wrapper after a normal call: it sees the outcome and cannot change it."""
    try:
        gen.send(outcome)
    except StopIteration:
        return
    gen.close()
    raise HookError(f"hook {spec.name}: a wrapper yields once")


def _finish_with_error(spec: HookSpec, gen: Generator[None, Outcome], exc: BaseException) -> None:
    """End a wrapper after the call raised: it sees the exception and cannot swallow it. A wrapper
    that handles it and returns is ignored; the original exception still reaches the caller. A
    wrapper that raises another exception while the call failed does not hide the first one."""
    try:
        gen.throw(exc)
    except StopIteration:
        return
    except BaseException:  # noqa: BLE001
        return
    gen.close()
