"""CL-852 (S6): jobs in observation mode. The registry's job list is only compared with the timers
the loader starts; the cadence rule is the registry's; every undo of the registry runs. In memory;
three tests."""

import asyncio
from enum import IntEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import APIRouter

from crewhub_loops.hooks import Dispatcher, Mode, Registration, Registry, hookimpl
from crewhub_loops.hooks import dispatch as dispatch_module
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.jobs import CORE_JOB_MIN_SECONDS, JOB_MAX_SECONDS, Job
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.plugins.context import PluginContext


def noop() -> None: ...


class Minute(IntEnum):  # SDK 1 accepted an int subclass as a cadence
    ONE = 60


def plugin_ctx(plugin_id: str, *seconds: int) -> Any:
    return SimpleNamespace(
        router=APIRouter(prefix=f"/api/plugins/{plugin_id}"),
        timers=[(s, noop) for s in seconds],
        undo=[],
    )


def _a_failed_observation_never_stops_a_start() -> None:
    """A SDK 1 plugin whose jobs fail the check, or whose timers cannot even be read (a cancelled
    task), still loads, with no jobs: the log call raising changes nothing."""

    class Cancelled:
        router = APIRouter(prefix="/api/plugins/c")
        undo: list[Any] = []

        @property
        def timers(self) -> Any:
            raise asyncio.CancelledError

    contexts = {"bad": plugin_ctx("bad", True), "cc": Cancelled()}  # True: not a cadence
    original = hook_load.log.warning

    def broken_log(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the log call itself fails")

    hook_load.log.warning = broken_log  # type: ignore[method-assign]
    hook_load._LOST.clear()
    try:
        services: dict[str, object] = {}
        hook_load.load(
            manifests=[
                SimpleNamespace(id=i, sdk=1, version="0.1.0", requires=SimpleNamespace(features={}))  # type: ignore[misc]
                for i in contexts
            ],
            sdk1_contexts=contexts,
            sdk2=[],
            load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
            services=services,
        )
    finally:
        hook_load.log.warning = original  # type: ignore[method-assign]
    dispatcher = services["hooks"]
    assert isinstance(dispatcher, Dispatcher)
    assert dispatcher.registry.table.jobs == ()  # both loaded, registered without jobs

    # the dispatcher's own warning is guarded the same way: a log call that raises is not seen
    def cancelling_log(*args: Any, **kwargs: Any) -> None:
        raise asyncio.CancelledError  # not an Exception: only a guard of its own stops it

    original_dispatch = dispatch_module.log.warning
    dispatch_module.log.warning = cancelling_log  # type: ignore[method-assign]
    try:
        dispatcher.observe_start_list([("zz", 60)])  # a mismatch: it warns, the log raises
    finally:
        dispatch_module.log.warning = original_dispatch  # type: ignore[method-assign]


def test_the_start_list_of_the_registry_equals_the_timers_the_loader_starts() -> None:
    _a_failed_observation_never_stops_a_start()
    contexts = {
        "git": plugin_ctx("git", 60, 60, 300),
        "hello": plugin_ctx("hello"),
        "bb": plugin_ctx("bb", 120, Minute.ONE),  # an IntEnum cadence still starts, as before
    }
    services: dict[str, object] = {}
    hook_load.load(
        manifests=[
            SimpleNamespace(id=i, sdk=1, version="0.1.0", requires=SimpleNamespace(features={}))  # type: ignore[misc]
            for i in contexts
        ],
        sdk1_contexts=contexts,
        sdk2=[],
        load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
        services=services,
    )
    dispatcher = services["hooks"]
    assert isinstance(dispatcher, Dispatcher)
    forwarded: list[list[tuple[str, int]]] = []
    observe = hook_load.start_observer(services)

    def recording(started: Any) -> None:
        forwarded.append(list(started))
        observe(started)

    registry = loader.PluginRegistry(
        installed={
            i: loader.Installed(SimpleNamespace(id=i), Path("."), 1, c)  # type: ignore[arg-type]
            for i, c in contexts.items()
        },
        observe_start=recording,
    )

    async def start_and_stop() -> None:
        loader.start_plugin_timers(registry)
        started = [(t.plugin_id, t.seconds) for t in registry.timers]
        # the loader's own list is unchanged: every timer, the cadences as given, in its order
        assert started == [("bb", 120), ("bb", 60), ("git", 60), ("git", 60), ("git", 300)]
        assert forwarded == [started]  # and the observation got exactly that list
        await loader.stop_plugin_timers(registry)

    asyncio.run(start_and_stop())
    assert dispatcher.observation.snapshot()["mismatches"] == {}  # the same set: silence
    dispatcher.observe_start_list(
        [("git", 60), ("git", 300), ("bb", 120), ("bb", 60)]
    )  # one timer missing
    dispatcher.observe_start_list(
        [("git", 60), ("git", 60), ("git", 300), ("bb", 120), ("bb", 60), ("x", 60)]
    )
    seen: Any = dispatcher.observation.snapshot()["mismatches"]
    assert set(seen) == {
        ("job_start 60s", "git", None),
        ("job_start 60s", "x", None),
    }  # counted, no raise


def test_the_twenty_second_minimum_is_the_cores_alone_and_a_cadence_outside_the_range_is_refused() -> (
    None
):
    def publish(core: bool, cadence: int) -> None:
        Registry(SPECS).publish([Registration("aa", core=core, jobs=(Job("j", cadence, noop),))])

    publish(True, CORE_JOB_MIN_SECONDS)  # a built-in owner may use 20 s
    publish(False, 60)
    publish(False, JOB_MAX_SECONDS)
    for core, cadence in (
        (False, CORE_JOB_MIN_SECONDS),
        (False, 59),
        (True, 19),
        (False, JOB_MAX_SECONDS + 1),
    ):
        with pytest.raises(HookRegistrationError, match="cadence"):
            publish(core, cadence)
    with pytest.raises(HookRegistrationError, match="twice"):
        Registry(SPECS).publish([Registration("aa", jobs=(Job("j", 60, noop), Job("j", 90, noop)))])
    with pytest.raises(HookRegistrationError, match="True or False"):  # "false" is truthy
        Registry(SPECS).publish([Registration("aa", core="false", jobs=(Job("j", 20, noop),))])  # type: ignore[arg-type]
    with pytest.raises(HookRegistrationError, match="a job is a Job"):
        Registry(SPECS).publish([Registration("aa", jobs=(("j", 60, noop),))])  # type: ignore[arg-type]


def test_every_undo_of_the_registry_runs_dependents_first_even_after_one_raises_and_never_in_observe() -> (
    None
):
    ran: list[str] = []

    def undo(name: str, how: str = "") -> Any:
        @hookimpl("on_unload")
        def impl() -> None:
            ran.append(name)
            if how == "raise":
                raise RuntimeError("an undo that fails")
            if how == "cancel":
                raise asyncio.CancelledError  # a cancelled task an undo looked at

        return impl

    registry = Registry(SPECS)
    registry.publish(
        [
            Registration("base", (undo("base"),), rank=0),
            Registration("mid", (undo("mid", "raise"),), rank=1),
            Registration("top", (undo("top", "cancel"),), rank=2),
        ]
    )
    dispatcher = Dispatcher(registry)
    assert dispatcher.unload() == 0 and ran == []  # observe, the default: nothing is called...
    calls: Any = dispatcher.observation.snapshot()["calls"]
    assert set(calls) == {("on_unload", f, None) for f in ("base", "mid", "top")}  # ...but seen
    dispatcher.set_mode("on_unload", Mode.EXECUTE)
    assert dispatcher.unload() == 2
    assert ran == ["top", "mid", "base"]  # dependents first; a raise and a cancel stop nobody
    # a phase or a wrapper on a reverse hook would break that order: refused
    with pytest.raises(HookRegistrationError, match="no phase"):
        Registry(SPECS).publish([Registration("aa", (_phased,), core=True)])

    # an SDK 1 undo that raises still raises as ever, and the registry's step still runs
    steps: list[str] = []

    def bad() -> None:
        raise RuntimeError("an SDK 1 undo")

    def registry_step() -> int:
        steps.append("registry")
        return 0

    context = object.__new__(PluginContext)  # an SDK 1 context, with only the undo list set
    context.undo = [bad]
    installed: Any = loader.Installed(
        SimpleNamespace(id="p"),  # type: ignore[arg-type]
        Path("."),
        1,
        context,
    )
    plugins = loader.PluginRegistry(installed={"p": installed}, unload_registered=registry_step)
    with pytest.raises(RuntimeError, match="an SDK 1 undo"):
        loader.unload_plugins(plugins)
    assert steps == ["registry"]


@hookimpl("on_unload", phase=1)
def _phased() -> None: ...
