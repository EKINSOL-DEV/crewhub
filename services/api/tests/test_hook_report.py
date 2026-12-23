"""CL-852 (S7): the boot check and the shape of what step 19 will generate docs from. In memory;
two tests."""

import importlib
import json
import logging
from typing import Any

import pytest

from crewhub_loops.hooks import Dispatcher, Registration, Registry, hookimpl
from crewhub_loops.hooks.events import EventDecl
from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import check_pending
from crewhub_loops.hooks.spec import HookSpec, Kind
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.plugins.errors import PluginError


def noop() -> None: ...


@hookimpl("on_event")
def _on_event(event_type: str) -> None: ...


def test_a_hook_with_no_call_site_and_not_declared_only_fails_the_boot_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forgotten = HookSpec("forgotten", Kind.COLLECT)  # declared, nobody calls it, nobody said so
    both = HookSpec(
        "both", Kind.COLLECT, caller="hooks.dispatch.Dispatcher.unload", declared_only=True
    )
    fine = HookSpec("fine", Kind.COLLECT, declared_only=True)
    assert check_pending([forgotten, both, fine]) == ["both", "forgotten"]
    assert check_pending(SPECS) == []  # every real hook has a call site or waits on purpose
    for spec in SPECS:  # and a named call site is a function that exists
        if spec.caller:
            *module, owner, name = spec.caller.split(".")
            holder = getattr(importlib.import_module("crewhub_loops." + ".".join(module)), owner)
            assert callable(getattr(holder, name)), spec.caller
    # the check is in `load()`: a hook with neither stops the start, with a sentence naming it
    monkeypatch.setattr(hook_load, "SPECS", (*SPECS, forgotten))
    with pytest.raises(PluginError, match="forgotten: each names exactly one") as stopped:
        hook_load.load(
            manifests=[],
            sdk2=[],
            load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
            services={},
        )
    assert stopped.value.reason == "hooks_invalid"


def test_describe_is_stable_and_the_observation_report_is_one_bounded_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    regs = [
        Registration("aa", (_on_event,), rank=0, jobs=(Job("b", 120, noop), Job("a", 60, noop))),
        Registration("bb", rank=1, jobs=(Job("c", 300, noop),)),
    ]

    def built(order: list[Registration]) -> Registry:
        registry = Registry(SPECS)
        registry.publish(order)
        return registry

    one, two = built(regs), built(regs[::-1])
    assert one.describe_installed() == two.describe_installed()  # registration order never shows
    d = Dispatcher(one, events=[EventDecl("ticket.created", False, True, "SomePayload")])
    api = d.describe_api("2.0.0")
    assert api == Dispatcher(
        two, events=[EventDecl("ticket.created", False, True, "SomePayload")]
    ).describe_api("2.0.0")
    assert json.loads(json.dumps(api)) == api  # plain data all the way down
    assert sorted(api) == [  # pinned
        "commands",
        "ctx",
        "events",
        "job_limits",
        "not_hooks",
        "specs",
        "version",
    ]
    assert [n["name"] for n in api["not_hooks"]] == ["route"]  # the one exception, said once
    assert sorted(d.describe_installed()) == ["capabilities", "impls", "jobs", "routes"]
    assert api["job_limits"] == {"min": 60, "core_min": 20, "max": 86400}
    assert api["events"] == [
        {
            "type": "ticket.created",
            "in_admin_list": False,
            "in_feed": True,
            "payload": "SomePayload",
        }
    ]
    # the API part is code only: it never changes with what is installed, and names no internal path
    assert api == Dispatcher(
        Registry(SPECS), events=[EventDecl("ticket.created", False, True, "SomePayload")]
    ).describe_api("2.0.0")
    assert all("caller" not in spec for spec in api["specs"])
    assert {s["name"]: s["status"] for s in api["specs"]} == {
        "after_event": "called",
        "compose_nudge": "declared_only",
        "compose_release_report": "declared_only",
        "delivery_check": "declared_only",
        "on_event": "called",
        "on_observation": "declared_only",
        "on_planned_scan": "declared_only",
        "on_state_changed": "declared_only",
        "on_unload": "called",
        "plan_automations": "declared_only",
        "plan_scheduled_slot": "declared_only",
        "check_scheduled_task": "declared_only",
        "plan_milestone": "declared_only",
        "plan_release": "declared_only",
        "plan_deploy": "declared_only",
    }
    assert [j["id"] for j in d.describe_installed()["jobs"]] == ["a", "b", "c"]  # rank, feature, id
    # the report: counts by hook, no names, one line
    unit: Any = type("U", (), {"enabled": lambda self, p: frozenset({"aa"})})()
    for project in ("pr_1", "pr_1", "pr_2"):
        d.observe_event(d.session(unit), "ticket.created", project, {})
    assert d.report() == {
        "calls": {"on_event": 3},
        "pairs": {"on_event": 2},
        "mismatches": {},
        "undeclared": 0,
        "failures": 0,
        "errors": 0,
        "dropped": 0,
    }
    line = d.report_line()
    assert "\n" not in line and line.startswith("hooks observation: calls: on_event=3;")
    # at shutdown the loader logs it ONCE; a raising log call or a broken report stops nothing
    services: dict[str, object] = {"hooks": d}
    plugins = loader.PluginRegistry(report_observation=hook_load.report_observer(services))
    with caplog.at_level(logging.INFO, logger=hook_load.log.name):
        loader.unload_plugins(plugins)
    assert [r.getMessage() for r in caplog.records if r.name == hook_load.log.name] == [line]

    def raising(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the log call fails")

    monkeypatch.setattr(hook_load.log, "info", raising)
    hook_load.report_observer(services)()  # a raising logger: the report itself never raises
    loader.unload_plugins(plugins)  # a raising logger: the shutdown goes on
    monkeypatch.setattr(d, "report_line", raising)
    hook_load._LOST.clear()
    loader.unload_plugins(plugins)  # a broken report: one trace, the shutdown goes on
    assert "the observation report could not be built" in hook_load._LOST
