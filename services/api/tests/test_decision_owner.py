"""CL-859 W3b: the four decision hooks are open to ONE feature (`DECISION_OWNERS`), only as a genuine
bundled built-in, and only `Session.run_targeted` runs them. In memory, no app, no database.

The threat model: honest mistakes (a copy, a half-changed package, a second id added by hand, a
generic way to call plugin code appearing), not a hostile edit of core."""

import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks import Dispatcher, Mode, Registration, Registry, hookimpl
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.hooks.errors import HookError
from crewhub_loops.hooks.nudge_views import (
    DECISION_HOOKS,
    DECISION_OWNERS,
    Allow,
    Composition,
    Decline,
    Eligibility,
)
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import bundled, hook_load
from crewhub_loops.plugins.errors import PluginError
from test_hooks_loading import bare

OWNER = "watchdog-nudge"
ANSWERS: dict[str, Callable[[], object]] = {
    "on_observation": lambda: Decline(reason="x"),
    "on_planned_scan": lambda: Eligibility(items=()),
    "delivery_check": lambda: Allow(),
    "compose_nudge": lambda: Composition(groups=()),
}
SCOPE_ARGS = {s.name: s.args for s in SPECS}


def test_the_owners_of_the_decision_hooks_are_exactly_one_and_a_bundled_built_in():
    assert DECISION_OWNERS == frozenset({"watchdog-nudge"})  # a second id is the coordinator's word
    assert DECISION_OWNERS <= bundled.BUNDLED_BUILT_INS
    assert DECISION_HOOKS == frozenset(ANSWERS)


def manifest_of(plugin_id: str) -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": plugin_id,
            "version": "0.1.0",
            "title": "T",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
        }
    )


def module_marking(spec: str) -> ModuleType:
    module = ModuleType("m")

    def register(ctx: Any) -> None:
        @hookimpl(spec)
        def impl(**_: object) -> object:
            return None

        impl.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
            [
                inspect.Parameter(a, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for a in SCOPE_ARGS[spec]
            ]
        )
        ctx.hooks.register(impl)

    module.register = register  # type: ignore[attr-defined]
    return module


@pytest.mark.parametrize("hook", sorted(DECISION_HOOKS))
def test_collect_takes_a_decision_hook_only_for_the_owner_and_refuses_it_otherwise(hook: str):
    manifest = manifest_of(OWNER)
    taken = hook_load.collect(
        manifest, module_marking(hook), bare(manifest), 0, decision_owner=True
    )
    assert len(taken.impls) == 1
    for kwargs in ({}, {"decision_owner": False}):  # the default is closed
        with pytest.raises(PluginError, match="not open to plugins yet") as refused:
            hook_load.collect(manifest, module_marking(hook), bare(manifest), 0, **kwargs)
        assert refused.value.reason == "hooks_invalid"


def prepare_with(plugin_id: str, isolated: set[str]) -> object:
    manifest = manifest_of(plugin_id)
    return hook_load.prepare(
        manifests=[manifest],
        sdk1_contexts={},
        sdk2=[(Path("/nowhere"), manifest)],
        load_module=lambda m, folder: module_marking("compose_nudge"),
        make_context=lambda m: bare(m),
        isolated=isolated,
    )


def test_the_loader_passes_the_exemption_only_to_the_owner_that_is_genuine():
    ok = prepare_with(OWNER, {OWNER})
    assert ok.registry.table.impls["compose_nudge"][0].feature_id == OWNER  # type: ignore[attr-defined]
    # the owner's id but not genuine (a copy, a changed byte, no bundled.json entry): refused as ever
    with pytest.raises(PluginError, match="not open to plugins yet"):
        prepare_with(OWNER, set())
    # a genuine built-in that is NOT an owner (release-report), and any other id: refused
    for plugin_id in ("release-report", "someone-else"):
        with pytest.raises(PluginError, match="not open to plugins yet"):
            prepare_with(plugin_id, {plugin_id})


class Unit:
    def __init__(self, on: dict[str, set[str]] | None = None) -> None:
        self.on = on or {}

    def enabled(self, project_id: str) -> set[str]:
        return self.on[project_id]

    @contextmanager
    def isolated(self) -> Iterator[None]:
        yield


def decision_impl(hook: str, answer: Callable[[], object] | None = None) -> Callable[..., object]:
    @hookimpl(hook)
    def impl(**kwargs: object) -> object:
        return (answer or ANSWERS[hook])()

    impl.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [inspect.Parameter(a, inspect.Parameter.POSITIONAL_OR_KEYWORD) for a in SCOPE_ARGS[hook]]
    )
    return impl


def world(
    impls: dict[str, dict[str, Callable[..., object]]], on: dict[str, set[str]] | None = None
) -> tuple[Dispatcher, Any]:
    """`impls`: feature id -> hook -> function, published straight into a registry (what the loader
    would have refused is exactly what a test needs to plant)."""
    registry = Registry(SPECS)
    registry.publish(
        [Registration(fid, tuple(by_hook.values()), rank=0) for fid, by_hook in impls.items()]
    )
    d = Dispatcher(registry)
    return d, d.session(Unit(on if on is not None else {"p1": {OWNER}}))


def kwargs_of(hook: str) -> dict[str, Any]:
    return {a: object() for a in SCOPE_ARGS[hook]}


def run(session: Any, hook: str, feature: str = OWNER, **more: Any) -> Targeted:
    project = {"project_id": "p1"} if hook in ("on_observation", "delivery_check") else {}
    return session.run_targeted(hook, feature, **{**project, **more, **kwargs_of(hook)})


@pytest.mark.parametrize("hook", sorted(DECISION_HOOKS))
def test_run_targeted_runs_the_one_named_implementation_and_gives_its_answer(hook: str):
    answer = ANSWERS[hook]()
    _, session = world({OWNER: {hook: decision_impl(hook, lambda: answer)}})
    got = run(session, hook)
    assert got == Targeted("ok", answer)


@pytest.mark.parametrize("hook", sorted(DECISION_HOOKS))
@pytest.mark.parametrize("mode", [Mode.OBSERVE, Mode.EXECUTE])
def test_session_call_never_runs_a_decision_hook_in_any_mode(hook: str, mode: Mode):
    ran: list[str] = []

    def answer() -> object:
        ran.append(hook)
        return ANSWERS[hook]()

    d, session = world({OWNER: {hook: decision_impl(hook, answer)}})
    d.set_mode(hook, mode)
    with pytest.raises(HookError, match="only through run_targeted"):
        session.call(hook, project_id="p1", **kwargs_of(hook))
    assert ran == []


def test_run_targeted_runs_nobody_else_and_reads_no_graph():
    """An implementation of another feature (planted straight into the registry, which the loader
    would refuse) is never run, whatever its rank or order; a non-decision hook is not reachable."""
    ran: list[str] = []

    def spy(hook: str) -> Callable[..., object]:
        return decision_impl(hook, lambda: ran.append(hook) or ANSWERS[hook]())

    _, session = world(
        {
            OWNER: {"compose_nudge": spy("compose_nudge")},
            "someone-else": {"compose_nudge": spy("compose_nudge")},
        }
    )
    assert run(session, "compose_nudge").status == "ok"
    assert ran == ["compose_nudge"]  # ONE run: the owner's, not "everyone who implements it"
    assert run(session, "compose_nudge", "someone-else").status == "missing"
    assert run(session, "compose_nudge", "release-report").status == "missing"
    assert session.run_targeted("on_state_changed", OWNER).status == "missing"
    assert session.run_targeted("no_such_hook", OWNER).status == "missing"
    assert ran == ["compose_nudge"]


def test_every_refusal_is_a_status_and_never_a_raise():
    other = {"p1": set()}
    _, absent = world({"x": {"compose_nudge": decision_impl("compose_nudge")}})
    assert run(absent, "compose_nudge").reason == "absent"  # the owner has no implementation
    _, off = world({OWNER: {"delivery_check": decision_impl("delivery_check")}}, on=other)
    assert run(off, "delivery_check").reason == "not_enabled"  # the project has not got the feature
    _, unread = world({OWNER: {"delivery_check": decision_impl("delivery_check")}}, on={})
    assert (
        run(unread, "delivery_check").reason == "not_enabled"
    )  # its features cannot be read: closed
    _, some = world({OWNER: {"delivery_check": decision_impl("delivery_check")}})
    assert (
        some.run_targeted("delivery_check", OWNER, facts=object()).reason == "bad_arguments"
    )  # no project
    assert (
        some.run_targeted("delivery_check", OWNER, project_id="p1").reason == "bad_arguments"
    )  # no args
    assert run(some, "delivery_check", extra=1).reason == "bad_arguments"  # an argument too many


def raising() -> object:
    raise RuntimeError("the plugin's private text")


async def _async_impl(**_: object) -> object:
    return Allow()


def test_a_raise_an_awaitable_and_a_wrong_answer_are_failed_or_malformed():
    cases = {
        "raise": (lambda: raising(), "failed"),
        "wrong class": (lambda: Allow(), "malformed"),  # compose_nudge must answer a Composition
        "nothing": (lambda: None, "malformed"),
        "a string": (lambda: "allow", "malformed"),
    }
    for label, (answer, status) in cases.items():
        _, session = world({OWNER: {"compose_nudge": decision_impl("compose_nudge", answer)}})
        got = run(session, "compose_nudge")
        assert (got.status, got.value) == (status, None), label

    @hookimpl("compose_nudge")
    def awaits(**_: object) -> object:
        return _async_impl()

    awaits.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [inspect.Parameter("input", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    )

    _, session = world({OWNER: {"compose_nudge": awaits}})
    assert run(session, "compose_nudge").status == "malformed"


def test_a_refusal_logs_one_line_per_kind_and_never_a_plugins_text(
    caplog: pytest.LogCaptureFixture,
):
    _, session = world(
        {
            OWNER: {
                "compose_nudge": decision_impl("compose_nudge", raising),
                "on_planned_scan": decision_impl("on_planned_scan"),
            }
        }
    )
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.hooks.dispatch"):
        for _ in range(3):
            run(session, "compose_nudge")  # a failure, three times
            run(session, "compose_nudge", "someone-else")  # a not_open, three times
        run(session, "on_planned_scan", extra=1)  # a third kind
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 3, lines
    assert all("run_targeted" in line for line in lines)
    assert not any("private text" in line or "someone-else" in line for line in lines)
    assert any("RuntimeError" in line for line in lines)  # the exception class only
