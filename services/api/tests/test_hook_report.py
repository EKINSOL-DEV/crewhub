"""CL-852 (S7): the boot check and the shape of what step 19 will generate docs from. In memory;
two tests."""

import importlib
import json
from typing import Any

from crewhub_loops.hooks import Dispatcher, Registration, Registry, hookimpl
from crewhub_loops.hooks.events import EventDecl
from crewhub_loops.hooks.jobs import Job
from crewhub_loops.hooks.registry import check_pending
from crewhub_loops.hooks.spec import HookSpec, Kind
from crewhub_loops.hooks.specs import SPECS


def noop() -> None: ...


@hookimpl("on_event")
def _on_event(event_type: str) -> None: ...


def test_a_hook_with_no_call_site_and_not_declared_only_fails_the_boot_check() -> None:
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


def test_describe_is_stable_and_the_observation_report_is_one_bounded_line() -> None:
    regs = [
        Registration("aa", (_on_event,), rank=0, jobs=(Job("b", 120, noop), Job("a", 60, noop))),
        Registration("bb", rank=1, jobs=(Job("c", 300, noop),)),
    ]

    def built(order: list[Registration]) -> Registry:
        registry = Registry(SPECS)
        registry.publish(order)
        return registry

    one, two = built(regs), built(regs[::-1])
    assert one.describe() == two.describe()  # registration order never shows
    text = json.dumps(one.describe(), sort_keys=True)
    assert json.loads(text) == one.describe()  # plain data all the way down
    described = one.describe()
    assert sorted(described) == ["capabilities", "declared", "impls", "jobs", "specs"]
    assert [j["id"] for j in described["jobs"]] == ["a", "b", "c"]  # by rank, feature, job id
    assert {s["name"]: s["caller"] or "declared only" for s in described["specs"]} == {
        "after_event": "hooks.dispatch.Dispatcher.observe_event",
        "on_event": "hooks.dispatch.Dispatcher.observe_event",
        "on_state_changed": "declared only",
        "on_unload": "hooks.dispatch.Dispatcher.unload",
    }
    # the report: counts by hook, no names, one line
    d = Dispatcher(one, events=[EventDecl("ticket.created", False, True)])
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
