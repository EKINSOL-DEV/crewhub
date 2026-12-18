"""CL-852 (S6): jobs in observation mode. The registry's job list is only compared with the timers
the loader starts; the cadence rule is the registry's; every undo of the registry runs. In memory;
three tests."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import APIRouter

from crewhub_loops.hooks import Dispatcher, Registration, Registry, hookimpl
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.jobs import CORE_JOB_MIN_SECONDS, JOB_MAX_SECONDS, Job
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load, loader


def noop() -> None: ...


def plugin_ctx(plugin_id: str, *seconds: int) -> Any:
    return SimpleNamespace(
        router=APIRouter(prefix=f"/api/plugins/{plugin_id}"),
        timers=[(s, noop) for s in seconds],
        undo=[],
    )


def test_the_start_list_of_the_registry_equals_the_timers_the_loader_starts() -> None:
    contexts = {
        "git": plugin_ctx("git", 60, 60, 300),
        "hello": plugin_ctx("hello"),
        "bb": plugin_ctx("bb", 120),
    }
    services: dict[str, object] = {}
    hook_load.load(
        manifests=[
            SimpleNamespace(id=i, version="0.1.0", requires=SimpleNamespace(features={}))  # type: ignore[misc]
            for i in contexts
        ],
        sdk1_contexts=contexts,
        sdk2=[],
        load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
        migrate=lambda m, f: None,
        services=services,
    )
    dispatcher = services["hooks"]
    assert isinstance(dispatcher, Dispatcher)
    registry = loader.PluginRegistry(
        installed={
            i: loader.Installed(SimpleNamespace(id=i), Path("."), 1, c)  # type: ignore[arg-type]
            for i, c in contexts.items()
        },
        observe_start=hook_load.start_observer(services),
    )

    async def start_and_stop() -> None:
        loader.start_plugin_timers(registry)
        assert len(registry.timers) == 4  # the loader's own list is unchanged: all four started
        await loader.stop_plugin_timers(registry)

    asyncio.run(start_and_stop())
    assert dispatcher.observation.snapshot()["mismatches"] == {}  # the same set: silence
    dispatcher.observe_start_list([("git", 60), ("git", 300), ("bb", 120)])  # one timer missing
    dispatcher.observe_start_list([("git", 60), ("git", 60), ("git", 300), ("bb", 120), ("x", 60)])
    seen: Any = dispatcher.observation.snapshot()["mismatches"]
    assert set(seen) == {
        ("job_start", "git", "60s"),
        ("job_start", "x", "60s"),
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


def test_every_undo_of_the_registry_runs_dependents_first_even_after_one_raises() -> None:
    ran: list[str] = []

    def undo(name: str, fail: bool = False) -> Any:
        @hookimpl("on_unload")
        def impl() -> None:
            ran.append(name)
            if fail:
                raise RuntimeError("an undo that fails")

        return impl

    registry = Registry(SPECS)
    registry.publish(
        [
            Registration("base", (undo("base"),), rank=0),
            Registration("mid", (undo("mid", fail=True),), rank=1),
            Registration("top", (undo("top"),), rank=2),
        ]
    )
    dispatcher = Dispatcher(registry)
    assert dispatcher.unload() == 1
    assert ran == ["top", "mid", "base"]  # a dependent goes before what it needs; base still ran
    assert dispatcher.observation.snapshot()["failure_count"] == 1
