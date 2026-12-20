"""CL-852 (S1): the dispatcher. One `Session` is one unit of work (one transaction, one request),
made from the caller's `Context`: the context knows which connection the project's features are
read from and what a rollback does not undo, so the dispatcher holds neither.

What a call does, in order:

1. find the hook (an unknown name is an error: a call site that names no hook is a bug);
2. read its mode; in `observe` mode (the default) nothing below may raise into the caller: a
   failure is counted and logged once;
3. check the keyword arguments are exactly the hook's, take the live table once (a publish during
   the call does not change it);
4. FILTER before any invocation, wrappers included: only the core's own implementations and the
   features the project has effective take part (an installation hook is not filtered by project);
5. in `observe` mode record who would be called and call nothing;
6. in `execute` mode run the wrappers around the implementations, by the failure policy of the
   hook's kind (`spec.py`).

Fail closed: a project whose effective features cannot be read is an error (`execute`) or a
counted call (`observe`), never "everyone is enabled". Implementations are synchronous; the
dispatcher is called inside the thread that owns the transaction.
"""

import asyncio
import inspect
import logging
import threading
import time
from collections.abc import Callable, Collection, Generator, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, Protocol

from crewhub_loops.hooks.commands import (
    COMMAND_NAMES,
    Capabilities,
    CommandActor,
    CommandRefused,
    Commands,
    WriteScope,
)
from crewhub_loops.hooks.errors import HookError, classify
from crewhub_loops.hooks.events import EVENT_HOOKS, ON_EVENT, EventDecl
from crewhub_loops.hooks.nudge_views import ANSWER_TYPES, DECISION_HOOKS, DECISION_OWNERS
from crewhub_loops.hooks.observe import Failure, Observation
from crewhub_loops.hooks.registry import Impl, Registry
from crewhub_loops.hooks.spec import HookSpec, Kind, Mode, Scope
from crewhub_loops.hooks.specs import ON_UNLOAD

log = logging.getLogger(__name__)


class Context(Protocol):
    """The caller's unit of work (a `Tx`, a reader, a test fake).

    `enabled(project_id)`: the project's effective feature IDs, read from THIS unit's connection
    (so a write sees its own uncommitted switch).

    `isolated()`: a context manager for one isolated implementation. It takes whatever a rollback
    must restore (a savepoint, and the in-memory bookkeeping a savepoint does not cover); when the
    body raises it undoes all of that and re-raises THE SAME exception. If it cannot undo, or
    cannot start (a read-only context), it raises something else: the dispatcher then stops with
    a `HookError` and runs no further implementation."""

    def enabled(self, project_id: str) -> Collection[str]: ...

    def isolated(self) -> AbstractContextManager[None]: ...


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


@dataclass(frozen=True)
class Targeted:
    """What `Session.run_targeted` answers. `ok` has the `value`, CLASS-checked (exactly one of the
    hook's answer classes, `ANSWER_TYPES`): its FIELDS are NOT validated, the caller validates them.
    Every other status has no value and a fixed `reason` word (never a plugin's text): the caller's
    own fail-closed path (a deny, a "nothing") is what runs."""

    status: Literal["ok", "missing", "failed", "malformed"]
    value: object = None
    reason: str = ""


@dataclass
class UnloadProgress:
    """One sequential dispatch. Check between callbacks even if the waiter has gone away."""

    total: int = 0
    deadline: float = float("inf")
    done: int = 0
    skipped: int = 0
    errors: int = 0
    expired: bool = False

    def may_start(self) -> bool:
        if time.monotonic() >= self.deadline:
            self.expired = True
        return not self.expired

    def finished(self, *, failed: bool) -> None:
        if self.may_start():
            self.done += 1
            self.errors += int(failed)


class Dispatcher:
    def __init__(
        self,
        registry: Registry,
        observation: Observation | None = None,
        commands: Mapping[str, Callable[..., Any]] | None = None,
        events: Iterable[EventDecl] = (),
        ctx_names: Iterable[str] = (),
    ) -> None:
        self.registry = registry
        # the names an SDK 2 plugin may use on its `ctx` (the server's, handed in once)
        self._ctx_names = tuple(sorted(ctx_names))
        # the core's command wrappers, handed in ONCE: a read-only copy that must hold exactly the
        # closed names; without it every command is refused
        if commands is not None and set(commands) != COMMAND_NAMES:
            raise HookError("the command table must hold exactly the closed command names")
        self._commands: Mapping[str, Callable[..., Any]] = MappingProxyType(dict(commands or {}))
        # the declared event types (`hooks/events.py`), read-only; an event outside them is counted
        self._events: Mapping[str, EventDecl] = MappingProxyType({e.type: e for e in events})
        # never a silent discard: without a recorder of its own the dispatcher keeps one in memory
        self.observation = Observation() if observation is None else observation
        self._modes: dict[str, Mode] = {}
        self._warned: set[tuple[str, str]] = set()
        # CL-859 W3e-2: the loader's enablement graph (what a reader unit of work needs to read the
        # effective features), and the shadow's end-of-run state for the shutdown line:
        # (`off` | `stopped` | `hung` | `failed`, items skipped, tainted 0 or 1); `failed` is ON
        # asked and nothing ran. Set by their owners.
        self.enablement_graph: object | None = None
        self.shadow_report: tuple[str, int, int] = ("off", 0, 0)

    def mode(self, spec: str) -> Mode:
        return self._modes.get(spec, Mode.OBSERVE)

    def set_mode(self, spec: str, mode: Mode) -> None:
        if self.registry.spec(spec) is None:
            raise HookError(f"there is no hook named {spec!r}")
        self._modes[spec] = Mode(mode)  # a string is read through the enum; an unknown word fails

    @property
    def has_event_subscribers(self) -> bool:
        """Any feature registered `on_event` or `after_event` (a wrapper is not a subscriber)."""
        impls = self.registry.table.impls
        return any(not i.wrapper for h in EVENT_HOOKS for i in impls.get(h.name, ()))

    def observe_start_list(self, started: Iterable[tuple[str, int]]) -> None:
        """S6, observation only: the registry's job list (feature, cadence) against the timers the
        loader STARTED. The same multiset is silence; any difference is a mismatch per (feature,
        cadence), counted and logged once. Never raises, never starts or stops anything."""
        try:
            want: dict[tuple[str, int], int] = {}
            for e in self.registry.table.jobs:
                want[(e.feature_id, e.cadence)] = want.get((e.feature_id, e.cadence), 0) + 1
            got: dict[tuple[str, int], int] = {}
            for key in started:
                got[key] = got.get(key, 0) + 1
            for key in sorted(want.keys() | got.keys()):
                if want.get(key, 0) != got.get(key, 0):
                    feature_id, cadence = key
                    # the cadence is in the hook word, the project slot stays a project (none)
                    if self.observation.mismatch(f"job_start {cadence}s", feature_id, None):
                        self.warn_once(
                            "job_start", f"start list differs for {feature_id} at {cadence}s"
                        )
        except Exception:  # noqa: BLE001 - observing never reaches the start
            try:
                self.observation.error()
            except Exception:  # noqa: BLE001
                self.record_lost()

    def unload(self, progress: UnloadProgress | None = None) -> int:
        """The server is stopping: the `on_unload` hook, through the one dispatch path like every
        other hook. In `observe` mode (the default, all of step 7) it records what WOULD be called,
        dependents before what they need, and calls nothing; in `execute` mode every
        implementation runs in that order and one failing never stops the others (a collect
        hook). Returns how many failed. A feature whose implementations raised is logged ONCE, by
        the class of its first exception only (`hooks: on_unload: <feature> raised (<Class>)`);
        every failure is still counted. An SDK 1 plugin's `ctx.on_unload` undos are the loader's
        own and unchanged. Never raises into a shutdown."""
        try:
            session = Session(self, _InstallationUnit())
            session.unloading = progress
            outcome = session.call(ON_UNLOAD.name)
            for failure in outcome.failures:  # one line per FEATURE: the first class is kept
                self.warn_once(
                    ON_UNLOAD.name,
                    f"{failure.feature_id} raised ({failure.error})",
                    key=failure.feature_id,
                )
            return len(outcome.failures)
        except Exception:  # noqa: BLE001 - observation-grade: nothing here stops a shutdown
            try:
                self.observation.error()
            except Exception:  # noqa: BLE001
                self.record_lost()
            return 0

    def describe_api(self, version: str) -> dict[str, Any]:
        """The hook API for a generated page: the registry's specs, commands and job limits, plus
        the version (the caller's: this package imports nothing of the server), the names an SDK 2
        plugin may use on its `ctx` (handed to the dispatcher by the loader) and every declared
        event type. Code only; never what was loaded."""
        data = self.registry.describe_api()
        data["version"] = version
        data["ctx"] = list(self._ctx_names)
        data["events"] = [
            {
                "type": e.type,
                "in_admin_list": e.in_admin_list,
                "in_feed": e.in_feed,
                "payload": e.payload,
            }
            for e in self._events.values()
        ]
        return dict(sorted(data.items()))

    def describe_installed(self) -> dict[str, Any]:
        """What this installation registered (`Registry.describe_installed`)."""
        return self.registry.describe_installed()

    def report(self) -> dict[str, object]:
        """The observation as plain, bounded data (the input of the one INFO line at shutdown):
        what WOULD have been called, by hook (calls, and how many different feature/project
        pairs), the mismatches and failures, and what was lost. In memory; nothing is stored."""
        seen = self.observation.snapshot()
        calls: dict[str, int] = {}
        pairs: dict[str, set[tuple[str, str | None]]] = {}
        for (spec, feature_id, project_id), n in seen["calls"].items():  # type: ignore[attr-defined]
            calls[spec] = calls.get(spec, 0) + n
            pairs.setdefault(spec, set()).add((feature_id, project_id))
        mismatches: dict[str, int] = {}
        for (spec, _feature, _project), n in seen["mismatches"].items():  # type: ignore[attr-defined]
            mismatches[spec] = mismatches.get(spec, 0) + n
        return {
            "calls": dict(sorted(calls.items())),
            "pairs": {k: len(v) for k, v in sorted(pairs.items())},
            "mismatches": dict(sorted(mismatches.items())),
            "undeclared": sum(seen["undeclared"].values()),  # type: ignore[attr-defined]
            "failures": seen["failure_count"],
            "errors": seen["errors"],
            "dropped": seen["dropped"],
        }

    def report_line(self) -> str:
        """`report()` as ONE line: fixed words and numbers only (no person's or ticket's name)."""
        r = self.report()

        def part(name: str, value: object) -> str:
            if isinstance(value, dict):
                value = ",".join(f"{k}={v}" for k, v in value.items()) or "none"
            return f"{name}: {value}"

        state, skipped, tainted = self.shadow_report
        shadow = f"shadow: {state}; shadow_skipped: {int(skipped)}; shadow_tainted: {int(tainted)}"
        # the seven old fields keep their names, order and meaning; the shadow's three come last
        return "hooks observation: " + "; ".join([*(part(k, v) for k, v in r.items()), shadow])

    def observing(self, ctx: Context) -> "Session":
        """The session an observer keeps for one unit of work (its events share one enablement)."""
        return Session(self, ctx)

    def observe_event(
        self,
        session: "Session",
        event_type: str,
        project_id: str | None,
        hardwired: Mapping[str, bool],
    ) -> None:
        """OBSERVATION of one emitted event, never an execution and never an exception. For each
        event hook, the subscribers EXECUTION WOULD CALL are chosen by the session's own rule (the
        same filter: effective in the project, core ones always, every implementation, wrappers
        left out) and recorded as `would_call`. `hardwired` is what the old code path decided, by
        feature ID (`{"automations": True}`: it is on there): a feature with a subscriber whose
        answer differs is a mismatch, counted and logged once per (hook, feature, project).
        Whatever fails here is counted in `observation.errors`, whatever the recorder does."""
        try:
            if event_type not in self._events:
                self.observation.undeclared_event(event_type)
            if project_id is None:
                return  # an installation-wide event has no project to filter by
            impls = self.registry.table.impls
            for hook in EVENT_HOOKS:
                every = impls.get(hook.name, ())
                chosen = session._filter(hook, every, project_id)
                session._observe(hook, chosen, project_id)
                if hook is not ON_EVENT:
                    continue  # the old path ran before the commit: compare that hook
                would = {i.feature_id for i in chosen if not i.wrapper}
                subscribers = {i.feature_id for i in every if not i.wrapper}
                for feature_id, did in sorted(hardwired.items()):
                    if feature_id in subscribers and (feature_id in would) != did:
                        if self.observation.mismatch(hook.name, feature_id, project_id):
                            self.warn_once(hook.name, f"mismatch for {feature_id} in {project_id}")
        except Exception:  # noqa: BLE001 - observing never reaches the write
            try:
                self.observation.error()
            except Exception:  # noqa: BLE001 - nor does a recorder that is itself broken
                self.record_lost()

    def record_lost(self) -> None:
        """The observation record itself failed: ONE log line per PROCESS (not per dispatcher),
        whatever the log call does (a failing log never leaves the observer path)."""
        if not _lost_logged:
            _lost_logged.append(True)
            try:
                log.warning("hooks: the observation record failed")
            except BaseException:  # noqa: BLE001, S110 - not even the log call may leave
                pass

    def session(self, ctx: Context) -> "Session":
        return Session(self, ctx)

    def warn_once(
        self, spec: str, what: str, exc: BaseException | None = None, *, key: str | None = None
    ) -> None:
        """One log line per hook and kind of trouble (`key`, when given, names the trouble instead
        of its text): which hook, the exception CLASS only."""
        seen = (spec, what if key is None else key)
        if seen not in self._warned:
            self._warned.add(seen)
            try:
                log.warning(
                    "hooks: %s: %s%s", spec, what, f" ({type(exc).__name__})" if exc else ""
                )
            except BaseException:  # noqa: BLE001, S110 - not even the log call may leave
                pass


_targeted_logged: set[tuple[str, str]] = (
    set()
)  # (hook, kind) of a `run_targeted` refusal, per process
_targeted_summarised: list[bool] = []  # the one "further refusals summarised" line was logged
_targeted_lock = threading.Lock()
TARGETED_MAX_KEYS = 64  # distinct (hook, kind) lines per process; above it ONE summary line


def _log_targeted_once(hook: str, kind: str, exc: BaseException | None) -> None:
    hook = hook[:60]  # a name core code passes; never unbounded text in a log line
    args: tuple[str, ...]
    with _targeted_lock:
        if (hook, kind) in _targeted_logged:
            return
        if len(_targeted_logged) >= TARGETED_MAX_KEYS:
            if _targeted_summarised:
                return
            _targeted_summarised.append(True)
            line, args = "hooks: run_targeted: further refusals summarised", ()
        else:
            _targeted_logged.add((hook, kind))
            line = "hooks: run_targeted %s: refused: %s%s"
            args = (hook, kind, f" ({type(exc).__name__})" if exc else "")
    try:
        log.warning(line, *args)
    except BaseException:  # noqa: BLE001, S110 - not even the log call may leave
        pass


_lost_logged: list[bool] = []  # a lost observation record is logged once per process


class _InstallationUnit:
    """The unit of work of an installation-scope hook: it has no project, so it is never asked."""

    def enabled(self, project_id: str) -> frozenset[str]:
        raise HookError("an installation hook has no project")

    def isolated(self) -> AbstractContextManager[None]:
        raise HookError("an installation hook has no transaction")


class Session:
    """One unit of work's dispatches. `vetoer` is the feature ID whose implementation raised in
    the last `call` of a veto hook (None when none did): the exception itself reaches the caller
    unchanged, so a call site can apply a rule like "a crash of a feature's own guard does not
    block switching that feature off"."""

    def __init__(self, dispatcher: Dispatcher, ctx: Context) -> None:
        self._d = dispatcher
        self._ctx = ctx
        self.unloading: UnloadProgress | None = None
        self._effective: dict[str, frozenset[str]] = {}
        self._closed = False
        self.vetoer: str | None = None

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """The unit of work is over: every `Commands` of this session refuses from now on."""
        self._closed = True

    @property
    def alive(self) -> bool:
        """Open, and the unit of work behind it (its transaction) not over."""
        return not self._closed and getattr(self._ctx, "alive", True) is not False

    def commands(self, feature_id: str, actor: CommandActor, project_id: str) -> Commands:
        """The commands `feature_id` declared, for `project_id`, as `actor`, valid until this
        session is closed. A feature that declared none (or is not registered) reaches none."""
        d = self._d
        caps = d.registry.table.capabilities.get(feature_id, Capabilities())
        return Commands(feature_id, caps, d._commands, self, actor, project_id)

    def write(self) -> AbstractContextManager[WriteScope]:
        """The unit's writing scope (a savepoint of its transaction), or a refusal when this unit
        of work cannot write."""
        opener = getattr(self._ctx, "write", None)
        if opener is None:
            raise CommandRefused("this unit of work cannot write")
        scope: AbstractContextManager[WriteScope] = opener()
        return scope

    def effective(self, project_id: str) -> frozenset[str]:
        """The project's effective features, resolved once per session."""
        found = self._effective.get(project_id)
        if found is None:
            read = self._ctx.enabled(project_id)
            if isinstance(read, str | bytes):
                raise TypeError("the effective features are a collection of IDs")
            found = self._effective[project_id] = frozenset(read)
        return found

    def call(self, spec_name: str, /, *, project_id: str | None = None, **kwargs: Any) -> Outcome:
        d = self._d
        self.vetoer = None
        spec = d.registry.spec(spec_name)
        if spec is None:
            raise HookError(f"there is no hook named {spec_name!r}")
        if spec.name in DECISION_HOOKS:  # CL-859 W3b: only `run_targeted` runs these, in any mode
            raise HookError(f"hook {spec.name}: it runs only through run_targeted")
        mode = d.mode(spec.name)
        try:
            return self._call(spec, mode, project_id, kwargs)
        except Exception as exc:  # noqa: BLE001 - observing never disturbs the caller
            if mode is not Mode.OBSERVE:
                raise
            return self._noted(spec, "a call that could not be observed", exc)

    def run_targeted(
        self, spec_name: str, feature_id: str, /, *, project_id: str | None = None, **kwargs: Any
    ) -> Targeted:
        """CL-859 W3b: run ONE implementation of a decision hook, named by feature, and nothing
        else: the hook must be one of `DECISION_HOOKS`, the feature one of `DECISION_OWNERS`, and
        the table (the published registry: a discarded, removed or unavailable built-in is not in
        it, and the dependency graph is never read) must hold exactly one implementation of that
        hook by that feature, enabled for the project when the hook is a project hook (an
        installation hook takes no project). The session must be open (a closed one has stale
        enablement). The mode is not read: this is how the watchdog's plugin is asked, in any
        mode. Every refusal is a `Targeted` with a fixed reason, logged once per hook and kind
        and process; nothing raises into the caller except KeyboardInterrupt and SystemExit."""
        d = self._d
        spec = d.registry.spec(spec_name)
        if spec is None or spec.name not in DECISION_HOOKS or feature_id not in DECISION_OWNERS:
            return self._refused(spec_name, "not_open")
        if not self.alive:
            return self._refused(spec.name, "closed")
        if set(kwargs) != set(spec.args) or (
            spec.scope is Scope.INSTALLATION and project_id is not None
        ):
            return self._refused(spec.name, "bad_arguments")
        mine = [i for i in d.registry.table.impls.get(spec.name, ()) if i.feature_id == feature_id]
        if len(mine) != 1 or mine[0].wrapper:
            return self._refused(spec.name, "absent")
        impl = mine[0]
        if spec.scope is Scope.PROJECT:
            if not project_id:
                return self._refused(spec.name, "bad_arguments")
            try:
                if not impl.core and impl.feature_id not in self.effective(project_id):
                    return self._refused(spec.name, "not_enabled")
            except Exception:  # noqa: BLE001 - the features could not be read: closed
                return self._refused(spec.name, "not_enabled")
        try:
            result = self._run(spec, impl, kwargs)
        except BaseException as exc:  # noqa: BLE001 - also a cancelled task, as `_run_guarded`
            if isinstance(exc, KeyboardInterrupt | SystemExit):
                raise
            try:  # counted apart: the legacy `failures` of the shutdown line never move for an ask
                d.observation.targeted_failure()
            except Exception:  # noqa: BLE001
                self._noted(spec, "a failure that could not be recorded", exc)
            return self._refused(
                spec.name, "malformed" if isinstance(exc, HookError) else "failed", exc
            )
        if type(result) not in ANSWER_TYPES[spec.name]:  # None, a bare base, a foreign subclass
            return self._refused(spec.name, "malformed")
        return Targeted("ok", result)

    def _refused(self, hook: str, kind: str, exc: BaseException | None = None) -> Targeted:
        """The one refusal: a fixed word, ONE log line per hook and kind in the whole process (the
        exception CLASS only, never a plugin's text). `hook` is the name the caller asked for (core
        code, never a plugin's text); the number of distinct (hook, kind) lines is capped."""
        _log_targeted_once(hook, kind, exc)
        status = "failed" if kind == "failed" else "malformed" if kind == "malformed" else "missing"
        return Targeted(status, None, kind)  # type: ignore[arg-type]

    def _noted(self, spec: HookSpec, what: str, exc: BaseException) -> Outcome:
        try:
            d = self._d
            d.observation.error()
            d.warn_once(spec.name, what, exc)
        except Exception:  # noqa: BLE001
            self._d.record_lost()
        return Outcome(observed=True)

    def _call(
        self, spec: HookSpec, mode: Mode, project_id: str | None, kwargs: dict[str, Any]
    ) -> Outcome:
        d = self._d
        if set(kwargs) != set(spec.args):
            raise HookError(f"hook {spec.name}: a call passes exactly {list(spec.args)}")
        if spec.scope is Scope.PROJECT and not project_id:
            raise HookError(f"hook {spec.name}: a project hook is called for a project")
        impls = d.registry.table.impls.get(spec.name, ())  # the table is read once
        if not impls:
            return Outcome(observed=mode is Mode.OBSERVE)
        try:
            chosen = self._filter(spec, impls, project_id)
        except Exception as exc:
            raise HookError(f"hook {spec.name}: the project's features could not be read") from exc
        if spec.reverse:
            chosen = chosen[::-1]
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
        for i in chosen:
            if not i.wrapper:
                self._d.observation.would_call(spec.name, i.feature_id, project_id)

    # ---- execute -----------------------------------------------------------------------------

    def _execute(
        self, spec: HookSpec, chosen: list[Impl], project_id: str | None, kwargs: dict[str, Any]
    ) -> Outcome:
        wrappers = [i for i in chosen if i.wrapper]
        impls = [i for i in chosen if not i.wrapper]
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
            _unwind_with_error(started, exc)
            raise
        pending = _unwind(spec, started, outcome)
        if pending is not None:
            raise pending
        return outcome

    def _body(
        self, spec: HookSpec, impls: list[Impl], project_id: str | None, kwargs: dict[str, Any]
    ) -> Outcome:
        values: list[object] = []
        called: list[str] = []
        failures: list[Failure] = []
        for impl in impls:
            if self.unloading is not None and not self.unloading.may_start():
                break
            if spec.kind is Kind.VETO:
                try:
                    result = self._run(spec, impl, kwargs)
                except Exception:
                    self.vetoer = impl.feature_id  # the call site can tell WHO (same exception)
                    raise
            else:
                result, failure = self._run_guarded(spec, impl, project_id, kwargs)
                if self.unloading is not None:
                    self.unloading.finished(failed=failure is not None)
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
        if result is None:
            return None
        if inspect.isawaitable(result):  # an async callable the registry could not see
            if inspect.iscoroutine(result):
                result.close()
            raise HookError(f"hook {spec.name}: {impl.feature_id} returned an awaitable")
        if spec.result is None or not isinstance(result, spec.result):
            raise HookError(
                f"hook {spec.name}: {impl.feature_id} returned a {type(result).__name__}"
            )
        return result

    def _run_guarded(
        self, spec: HookSpec, impl: Impl, project_id: str | None, kwargs: dict[str, Any]
    ) -> tuple[object, Failure | None]:
        """One implementation of an `isolate` or `collect` hook. Only the implementation's OWN
        exception is caught; a failure of the context (start, rollback, restore) is a `HookError`
        that reaches the caller, and no further implementation runs."""
        own: BaseException | None = None
        result: object = None
        if spec.kind is Kind.ISOLATE:
            try:
                with self._ctx.isolated():
                    try:
                        result = self._run(spec, impl, kwargs)
                    except Exception as exc:
                        own = exc
                        raise
            except Exception as exc:
                if exc is not own:  # the context failed (to start, or to undo what it should)
                    raise HookError(
                        f"hook {spec.name}: the unit of work could not isolate"
                    ) from exc
            else:
                if own is not None:  # the context swallowed the exception: the undo is unknown
                    raise HookError(f"hook {spec.name}: the unit of work hid a failure")
        else:
            try:
                result = self._run(spec, impl, kwargs)
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
                # isolated by the hook's kind; a cancelled task an undo looked at (`task.result()`)
                # raises CancelledError, which must not skip the other implementations
                own = exc
        if own is None:
            return result, None
        failure = Failure(spec.name, impl.feature_id, project_id, classify(own), type(own).__name__)
        try:
            self._d.observation.failure(failure)
        except Exception:  # noqa: BLE001
            self._noted(spec, "a failure that could not be recorded", own)
        return None, failure


def _pick(impl: Impl, kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if k in impl.params}


def _unwind(
    spec: HookSpec, started: list[Generator[None, Outcome]], outcome: Outcome
) -> BaseException | None:
    """End every started wrapper after a normal call, innermost first. A wrapper sees the outcome
    and cannot change it. A wrapper that raises or yields again does not stop the others: they are
    ended with that error, and the first error is returned for the caller to raise."""
    pending: BaseException | None = None
    for gen in reversed(started):
        if pending is not None:
            _end_with_error(gen, pending)
            continue
        try:
            gen.send(outcome)
        except StopIteration:
            continue
        except Exception as exc:  # noqa: BLE001
            pending = exc
            continue
        _close(gen)
        pending = HookError(f"hook {spec.name}: a wrapper yields once")
    return pending


def _unwind_with_error(started: list[Generator[None, Outcome]], exc: BaseException) -> None:
    """End every started wrapper after the call raised: each sees the exception and cannot swallow
    it. Nothing a wrapper does here replaces `exc`: the caller re-raises it."""
    for gen in reversed(started):
        _end_with_error(gen, exc)


def _end_with_error(gen: Generator[None, Outcome], exc: BaseException) -> None:
    try:
        gen.throw(exc)
    except BaseException:  # noqa: BLE001 - it returned, raised or yielded again: all ignored
        return
    _close(gen)


def _close(gen: Generator[None, Outcome]) -> None:
    try:
        gen.close()
    except Exception:  # noqa: BLE001 - a generator that ignores the close
        log.warning("hooks: a wrapper ignored the end of its call")
