"""Watchdog, report and automation decisions, each with a single owner.
Only a genuine bundled built-in can register an owned decision and only `Session.run_targeted` runs it.

The threat model: honest mistakes (a copy, a half-changed package, a second id added by hand, a
generic way to call plugin code appearing), not a hostile edit of core."""

import asyncio
import gc
import inspect
import logging
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.hooks import (
    Dispatcher,
    Mode,
    Registration,
    Registry,
    dispatch,
    hookimpl,
    nudge_views,
)
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.hooks.errors import HookError
from crewhub_loops.hooks.nudge_views import (
    ANSWER_TYPES,
    DECISION_HOOKS,
    DECISION_OWNERS,
    Allow,
    AutomationDecision,
    Composition,
    Decline,
    DeliveryAnswer,
    DeployDecision,
    Eligibility,
    MilestoneDecision,
    ObservationAnswer,
    ReleaseDecision,
    ReleaseReportComposition,
    ScheduledDecision,
    ScheduledTaskCheck,
)
from crewhub_loops.hooks.spec import HookSpec, Kind
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import bundled, hook_load
from crewhub_loops.plugins.errors import PluginError
from test_bundled_exemption import inventory, make
from test_hooks_loading import app_for, bare

OWNER = "watchdog-nudge"
REPORT = "release-report"
REPORT_HOOK = "compose_release_report"
OWNERS = {
    "on_observation": OWNER,
    "on_planned_scan": OWNER,
    "delivery_check": OWNER,
    "compose_nudge": OWNER,
    REPORT_HOOK: REPORT,
    "plan_automations": "automations",
    "plan_scheduled_slot": "scheduled-tasks",
    "check_scheduled_task": "scheduled-tasks",
    "plan_milestone": "milestones",
    "plan_release": "releases",
    "plan_deploy": "deploy",
}
ANSWERS: dict[str, Callable[[], object]] = {
    "plan_automations": lambda: AutomationDecision(rules=()),
    "plan_milestone": lambda: MilestoneDecision(action="active"),
    "plan_release": lambda: ReleaseDecision(action="withdraw"),
    "plan_deploy": lambda: DeployDecision(state="running"),
    "plan_scheduled_slot": lambda: ScheduledDecision(skip=None),
    "check_scheduled_task": lambda: ScheduledTaskCheck(broken=()),
    "on_observation": lambda: Decline(reason="x"),
    "on_planned_scan": lambda: Eligibility(items=()),
    "delivery_check": lambda: Allow(),
    "compose_nudge": lambda: Composition(groups=()),
    REPORT_HOOK: lambda: ReleaseReportComposition(
        title="Release", summary="Published", lines=("No tickets",), bullets=(), keys_only=()
    ),
}
SCOPE_ARGS = {s.name: s.args for s in SPECS}


def test_each_decision_has_exactly_one_bundled_owner():
    assert (
        DECISION_OWNERS
        == {
            "automations",
            "deploy",
            "milestones",
            "release-report",
            "releases",
            "scheduled-tasks",
            "watchdog-nudge",
        }
        == bundled.BUNDLED_BUILT_INS
    )
    assert DECISION_HOOKS == frozenset(ANSWERS) == frozenset(OWNERS)
    assert nudge_views.DECISION_OWNER_BY_HOOK == OWNERS


def manifest_of(plugin_id: str) -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": plugin_id,
            "version": "0.1.0",
            "title": "T",
            "sdk": 2,
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
            "listens": True,  # one of them uses after_event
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


@pytest.mark.parametrize("hook", sorted(ANSWERS))
def test_collect_takes_a_decision_hook_only_for_the_owner_and_refuses_it_otherwise(hook: str):
    manifest = manifest_of(OWNERS[hook])
    taken = hook_load.collect(
        manifest, module_marking(hook), bare(manifest), 0, decision_owner=True
    )
    assert len(taken.impls) == 1
    for kwargs in ({}, {"decision_owner": False}):  # the default is closed
        with pytest.raises(PluginError, match="not open to plugins yet") as refused:
            hook_load.collect(manifest, module_marking(hook), bare(manifest), 0, **kwargs)
        assert refused.value.reason == "hooks_invalid"


@pytest.mark.parametrize("hook", sorted(DECISION_HOOKS))
def test_a_loader_exemption_alone_never_grants_a_hook_to_a_different_builtin(hook: str):
    manifest = manifest_of(REPORT if OWNERS[hook] == OWNER else OWNER)
    with pytest.raises(PluginError, match="not open to plugins yet") as refused:
        hook_load.collect(manifest, module_marking(hook), bare(manifest), 0, decision_owner=True)
    assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", manifest.id)


def prepare_with(
    plugin_id: str,
    isolated: set[str],
    *,
    removals_read: bool = True,
    module: ModuleType | None = None,
) -> Any:
    manifest = manifest_of(plugin_id)
    return hook_load.prepare(
        manifests=[manifest],
        sdk2=[(Path("/nowhere"), manifest)],
        load_module=lambda m, folder: module or module_marking("compose_nudge"),
        make_context=lambda m: bare(m),
        isolated=isolated,
        decisions_open=removals_read,
    )


def module_calling(register: Callable[[Any], None]) -> ModuleType:
    module = ModuleType("m")
    module.register = register  # type: ignore[attr-defined]
    return module


def marked(hook: str, name: str = "impl") -> Callable[..., object]:
    @hookimpl(hook)
    def impl(**_: object) -> object:
        return None

    impl.__name__ = name
    impl.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [inspect.Parameter(a, inspect.Parameter.POSITIONAL_OR_KEYWORD) for a in SCOPE_ARGS[hook]]
    )
    return impl


@pytest.fixture(autouse=True)
def fresh_refusal_log() -> None:
    dispatch._targeted_logged.clear()  # one line per hook and kind PER PROCESS: each test starts fresh
    dispatch._targeted_summarised.clear()


def test_the_loader_passes_the_exemption_only_to_the_owner_that_is_genuine():
    ok = prepare_with(OWNER, {OWNER})
    assert ok.registry.table.impls["compose_nudge"][0].feature_id == OWNER  # type: ignore[attr-defined]
    # the owner's id but not genuine (a copy, a changed byte, no bundled.json entry): refused as ever
    with pytest.raises(PluginError, match="not open to plugins yet"):
        prepare_with(OWNER, set())
    # the removals could not be read: no built-in gets the decision hooks (fail closed, this exemption only)
    with pytest.raises(PluginError, match="not open to plugins yet"):
        prepare_with(OWNER, {OWNER}, removals_read=False)
    # A genuine built-in which owns a different decision, and any other id.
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
    project = (
        {"project_id": "p1"}
        if hook
        in (
            "on_observation",
            "delivery_check",
            REPORT_HOOK,
            "plan_automations",
            "plan_scheduled_slot",
            "plan_deploy",
            "plan_release",
            "plan_milestone",
        )
        else {}
    )
    return session.run_targeted(hook, feature, **{**project, **more, **kwargs_of(hook)})


@pytest.mark.parametrize("hook", sorted(ANSWERS))
def test_run_targeted_runs_the_one_named_implementation_and_gives_its_answer(hook: str):
    answer = ANSWERS[hook]()
    owner = OWNERS[hook]
    _, session = world({owner: {hook: decision_impl(hook, lambda: answer)}}, on={"p1": {owner}})
    got = run(session, hook, owner)
    assert got == Targeted("ok", answer)


@pytest.mark.parametrize("hook", sorted(DECISION_HOOKS))
@pytest.mark.parametrize("mode", [Mode.OBSERVE, Mode.EXECUTE])
def test_session_call_never_runs_a_decision_hook_in_any_mode(hook: str, mode: Mode):
    ran: list[str] = []

    def answer() -> object:
        ran.append(hook)
        pytest.fail("A decision hook ran through generic dispatch")

    owner = OWNERS[hook]
    d, session = world({owner: {hook: decision_impl(hook, answer)}}, on={"p1": {owner}})
    d.set_mode(hook, mode)
    with pytest.raises(HookError, match="only through run_targeted"):
        session.call(hook, project_id="p1", **kwargs_of(hook))
    assert ran == []


@pytest.mark.parametrize("feature", [OWNER, "another"])
def test_report_composition_is_closed_to_every_other_feature(feature: str):
    def register_then_fail(ctx: Any) -> None:
        ctx.hooks.register(marked(REPORT_HOOK))
        raise ValueError("unavailable")

    for module in (module_marking(REPORT_HOOK), module_calling(register_then_fail)):
        with pytest.raises(PluginError, match="compose_release_report is not open") as refused:
            prepare_with(feature, {feature}, module=module)
        assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", feature)

    def unexpected() -> object:
        pytest.fail("A reserved report hook ran")

    _, session = world(
        {feature: {REPORT_HOOK: decision_impl(REPORT_HOOK, unexpected)}}, on={"p1": {feature}}
    )
    got = session.run_targeted(REPORT_HOOK, feature, project_id="p1", facts=object())
    assert got == Targeted("missing", reason="not_open")


@pytest.mark.parametrize(
    ("hook", "other"),
    [
        (name, other)
        for name, owner in sorted(OWNERS.items())
        for other in sorted(DECISION_OWNERS)
        if owner != other
    ],
)
def test_owners_refuse_cross_registration_and_cross_dispatch(hook: str, other: str):
    owner = OWNERS[hook]
    other_hook = next(name for name, feature in OWNERS.items() if feature == other)

    def mixed(ctx: Any) -> None:
        ctx.hooks.register(marked(other_hook), marked(hook))

    def mixed_then_failed(ctx: Any) -> None:
        mixed(ctx)
        raise ValueError("unavailable")

    for register in (mixed, mixed_then_failed):
        with pytest.raises(PluginError, match=f"{hook} is not open") as refused:
            prepare_with(other, {other}, module=module_calling(register))
        assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", other)

    _, session = world({other: {hook: decision_impl(hook)}}, on={"p1": {owner, other}})
    assert run(session, hook, other) == Targeted("missing", reason="not_open")


def test_automation_registration_failure_discards_only_the_package():
    with pytest.raises(PluginError, match="plan_automations is not open"):
        prepare_with(
            "automations",
            {"automations"},
            removals_read=False,
            module=module_marking("plan_automations"),
        )

    def failed(ctx: Any) -> None:
        ctx.hooks.register(marked("plan_automations"))
        raise ValueError("unavailable")

    prepared = prepare_with("automations", {"automations"}, module=module_calling(failed))
    assert prepared.unavailable == {"automations": "register_failed"}
    assert "automations" not in prepared.graph.absent
    assert "plan_automations" not in prepared.registry.table.impls
    (observer,) = prepared.registry.table.impls["on_event"]
    assert observer.feature_id == "automations"
    assert observer.fn is hook_load._automations_observed
    prepared = prepare_with(
        "automations", {"automations"}, module=module_marking("plan_automations")
    )
    assert [i.feature_id for i in prepared.registry.table.impls["on_event"]] == ["automations"]
    assert [i.feature_id for i in prepared.registry.table.impls["plan_automations"]] == [
        "automations"
    ]


def test_report_registration_requires_genuine_package_and_readable_removals():
    module = module_marking(REPORT_HOOK)
    for isolated, read in ((set(), True), ({REPORT}, False)):
        with pytest.raises(PluginError, match="compose_release_report is not open"):
            prepare_with(REPORT, isolated, removals_read=read, module=module)

    def duplicate(ctx: Any) -> None:
        ctx.hooks.register(marked(REPORT_HOOK, "first"), marked(REPORT_HOOK, "second"))

    with pytest.raises(PluginError, match="one implementation of each decision hook"):
        prepare_with(REPORT, {REPORT}, module=module_calling(duplicate))

    def own_failure(ctx: Any) -> None:
        ctx.hooks.register(marked(REPORT_HOOK))
        raise ValueError("unavailable")

    prepared = prepare_with(REPORT, {REPORT}, module=module_calling(own_failure))
    assert prepared.unavailable == {REPORT: "register_failed"}
    assert REPORT_HOOK not in prepared.registry.table.impls


@pytest.mark.parametrize("hook", ["on_event", "after_event", "on_state_changed"])
def test_ordinary_sdk_registrations_still_need_no_decision_exemption(hook: str):
    prepared = prepare_with("ordinary", set(), removals_read=False, module=module_marking(hook))
    assert "ordinary" in {i.feature_id for i in prepared.registry.table.impls[hook]}


def test_a_mixed_registration_needs_every_pair_even_when_the_builtin_is_discarded(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(nudge_views, "DECISION_OWNER_BY_HOOK", {"compose_nudge": OWNER})

    def register(ctx: Any) -> None:
        ctx.hooks.register(marked("compose_nudge"))
        ctx.hooks.register(marked("delivery_check"))

    def fail_after_register(ctx: Any) -> None:
        register(ctx)
        raise ValueError("unavailable")

    for fn in (register, fail_after_register):
        with pytest.raises(PluginError, match="delivery_check is not open") as refused:
            prepare_with(OWNER, {OWNER}, module=module_calling(fn))
        assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", OWNER)


def test_an_unowned_decision_stays_closed_even_with_a_published_implementation(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(nudge_views, "DECISION_OWNER_BY_HOOK", {"compose_nudge": OWNER})
    ran: list[str] = []

    def answer() -> Allow:
        ran.append("delivery_check")
        return Allow()

    _, session = world(
        {
            OWNER: {
                "compose_nudge": decision_impl("compose_nudge"),
                "delivery_check": decision_impl("delivery_check", answer),
            }
        }
    )
    assert run(session, "compose_nudge").status == "ok"
    assert run(session, "delivery_check") == Targeted("missing", reason="not_open")
    with pytest.raises(HookError, match="only through run_targeted"):
        session.call("delivery_check", project_id="p1", facts=object())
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


def test_an_unreadable_removal_table_is_told_from_an_empty_one():
    from test_bundled_builtins import BrokenDb

    assert bundled.read_removals(BrokenDb()) is None  # type: ignore[arg-type]


@pytest.fixture
def answer_subclass() -> Iterator[Callable[[str, type], type]]:
    """Keep test classes out of the next reader of the real views' __subclasses__()."""
    created: list[weakref.ReferenceType[type]] = []

    def make_subclass(name: str, base: type) -> type:
        cls = type(name, (base,), {})
        created.append(weakref.ref(cls))
        return cls

    yield make_subclass
    # Each class refers to itself through its MRO. Automatic collection is off during tests,
    # so these cycles are still young when the test frame has released its references.
    gc.collect(0)
    assert all(ref() is None for ref in created)


@pytest.mark.parametrize("hook", sorted(ANSWERS))
def test_only_the_exact_answer_classes_are_ok(
    hook: str, answer_subclass: Callable[[str, type], type]
):
    assert set(ANSWER_TYPES) == DECISION_HOOKS
    base = {"on_observation": ObservationAnswer, "delivery_check": DeliveryAnswer}.get(hook)
    foreign: list[Callable[[], object]] = []
    if base is not None:  # the two hooks whose result class is a base
        foreign = [lambda: base(), lambda: answer_subclass("Hold", base)()]
    sub = answer_subclass("Sub", type(ANSWERS[hook]()))  # a subclass of a real answer class
    foreign.append(lambda: sub.__new__(sub))
    for build in foreign:
        owner = OWNERS[hook]
        _, session = world({owner: {hook: decision_impl(hook, build)}}, on={"p1": {owner}})
        got = run(session, hook, owner)
        assert (got.status, got.reason) == ("malformed", "malformed"), hook


def test_a_closed_session_is_refused_before_its_cached_enablement_is_read():
    on = {"p1": {OWNER}}
    _, session = world({OWNER: {"delivery_check": decision_impl("delivery_check")}}, on=on)
    assert run(session, "delivery_check").status == "ok"  # enabled: cached
    session.close()
    on["p1"].clear()  # the feature is switched off
    got = run(session, "delivery_check")
    assert (got.status, got.reason) == ("missing", "closed")


def test_the_exact_implementation_runs_and_a_second_one_of_the_owner_cannot_exist():
    ran: list[str] = []

    def spy(feature: str, hook: str) -> Callable[..., object]:
        return decision_impl(hook, lambda: ran.append(feature) or ANSWERS[hook]())

    _, session = world(
        {
            OWNER: {"compose_nudge": spy(OWNER, "compose_nudge")},
            "someone-else": {"compose_nudge": spy("someone-else", "compose_nudge")},
        }
    )
    assert run(session, "compose_nudge").status == "ok"
    assert ran == [OWNER]  # the owner's, and not the other feature's
    # two different functions of the owner for one decision hook are refused at registration
    manifest = manifest_of(OWNER)

    def register_two(ctx: Any) -> None:
        ctx.hooks.register(marked("compose_nudge", "one"))
        ctx.hooks.register(marked("compose_nudge", "two"))

    with pytest.raises(PluginError, match="one implementation of each decision hook"):
        hook_load.collect(
            manifest, module_calling(register_two), bare(manifest), 0, decision_owner=True
        )


def test_a_non_decision_hook_of_the_owner_is_not_open_and_its_function_does_not_run():
    ran: list[str] = []

    @hookimpl("on_state_changed")
    def changed(feature_id: str, enabled: bool) -> None:
        ran.append("ran")

    _, session = world({OWNER: {"on_state_changed": changed}})
    got = session.run_targeted("on_state_changed", OWNER, feature_id="x", enabled=True)
    assert (got.status, got.reason) == ("missing", "not_open")
    assert ran == []


def test_a_cancelled_task_and_a_raise_are_failed_and_counted_apart_from_the_legacy_failures():
    for error in (asyncio.CancelledError(), RuntimeError("x")):

        def boom(error: BaseException = error) -> object:
            raise error

        d, session = world({OWNER: {"compose_nudge": decision_impl("compose_nudge", boom)}})
        got = run(session, "compose_nudge")
        assert (got.status, got.reason) == ("failed", "failed")
        # counted APART: the old `failures` of the shutdown line never move for an ask
        assert d.observation.failure_count == 0 and not d.observation.failures
        assert d.observation.targeted_failures == 1
        assert d.report()["failures"] == 0


def test_an_installation_hook_takes_no_project():
    _, session = world({OWNER: {"compose_nudge": decision_impl("compose_nudge")}})
    got = session.run_targeted("compose_nudge", OWNER, project_id="p1", input=object())
    assert (got.status, got.reason) == ("missing", "bad_arguments")


def test_the_refusal_line_is_once_per_hook_and_kind_in_the_whole_process(
    caplog: pytest.LogCaptureFixture,
):
    sessions = [
        world({OWNER: {"compose_nudge": decision_impl("compose_nudge", raising)}})[1]
        for _ in range(2)
    ]  # two dispatchers
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.hooks.dispatch"):
        for session in sessions:
            run(session, "compose_nudge")
            run(session, "compose_nudge", "someone-else")
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 2, lines  # failed + not_open, once each, however many dispatchers
    assert any("compose_nudge" in line and "failed" in line for line in lines)
    assert not any("someone-else" in line for line in lines)


def test_feature_id_and_spec_name_are_positional_only():
    _, session = world({OWNER: {"on_state_changed": marked("on_state_changed")}})
    # `feature_id` is an argument of on_state_changed: it must not collide with ours
    got = session.run_targeted("on_state_changed", OWNER, feature_id="x", enabled=True)
    assert got.reason == "not_open"


@pytest.mark.parametrize("owner", [True, False])
@pytest.mark.parametrize("feature", [OWNER, REPORT])
@pytest.mark.parametrize("hook", ["compose_nudge", REPORT_HOOK])
def test_a_decision_function_is_never_a_timer_or_a_route_handler(
    owner: bool, feature: str, hook: str
):
    manifest = manifest_of(feature)

    def as_timer(ctx: Any) -> None:
        fn = marked(hook)
        ctx.every(60, fn)

    def as_route(ctx: Any) -> None:
        fn = marked(hook)
        ctx.router.get("/x")(fn)

    for register in (as_timer, as_route):
        with pytest.raises(PluginError, match="timer or a route handler") as refused:
            hook_load.collect(
                manifest, module_calling(register), bare(manifest), 0, decision_owner=owner
            )
        assert refused.value.reason == "hooks_invalid"


def test_what_a_discarded_built_in_registered_is_held_to_the_same_rule():
    def registers_then_fails(ctx: Any) -> None:
        ctx.hooks.register(marked("compose_nudge"))
        raise ValueError("its own failure")

    module = module_calling(registers_then_fails)
    # a genuine built-in that is NOT the owner: its own failure must not hide the refusal
    with pytest.raises(PluginError, match="not open to plugins yet"):
        prepare_with("release-report", {"release-report"}, module=module)
    # the owner: an ordinary discard (unavailable), the start goes on
    prepared = prepare_with(OWNER, {OWNER}, module=module)
    assert prepared.unavailable == {OWNER: "register_failed"}
    assert "compose_nudge" not in prepared.registry.table.impls


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_an_interrupt_or_an_exit_is_not_swallowed(stop: type[BaseException]):
    def stops() -> object:
        raise stop()

    _, session = world({OWNER: {"compose_nudge": decision_impl("compose_nudge", stops)}})
    with pytest.raises(stop):
        run(session, "compose_nudge")


OWNER_SOURCE = (
    "from crewhub_loops.hooks import hookimpl\n\n"
    "def register(ctx):\n"
    "    @hookimpl('compose_nudge')\n"
    "    def compose(input):\n"
    "        return None\n\n"
    "    ctx.hooks.register(compose)\n"
)


def owner_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The loader's REAL path: a genuine bundled `watchdog-nudge` (its folder and its `bundled.json`
    entry) that implements a decision hook, started through `setup_plugins`."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    make(program, OWNER)
    (program / OWNER / "plugin.py").write_text(OWNER_SOURCE)
    inventory(program, {OWNER: str(bundled.package_sha256(program / OWNER))})
    return app_for(tmp_path, program)


def test_the_loader_collects_a_genuine_owner_when_the_removals_were_read_and_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = owner_app(tmp_path, monkeypatch)
    with TestClient(app):
        dispatcher = app.state.chl.services[hook_load.HOOKS_SERVICE_KEY]
        impls = dispatcher.registry.table.impls["compose_nudge"]
        assert [i.feature_id for i in impls] == [OWNER]


def test_the_loader_refuses_a_genuine_owner_when_the_removals_could_not_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(bundled, "read_removals", lambda db: None)  # what an unreadable table gives
    app = owner_app(tmp_path, monkeypatch)
    with pytest.raises(PluginError, match="not open to plugins yet") as refused:
        with TestClient(app):
            pass
    assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", OWNER)


def test_feature_id_is_a_reserved_argument_name_except_for_the_one_hook_that_had_it():
    with pytest.raises(ValueError, match="feature_id"):
        HookSpec("another", Kind.COLLECT, args=("feature_id",))
    with pytest.raises(ValueError, match="feature_id"):
        HookSpec("on_unload", Kind.COLLECT, args=("feature_id", "enabled"))  # not its exception
    HookSpec("on_state_changed", Kind.COLLECT, args=("feature_id", "enabled"))  # the named one
    with pytest.raises(ValueError, match="project_id"):  # the exception is narrow: only feature_id
        HookSpec("on_state_changed", Kind.COLLECT, args=("project_id",))
    assert all(
        "feature_id" not in s.args for s in SPECS if s.name != "on_state_changed"
    )  # nobody else has it


def test_the_same_refusal_on_two_hooks_through_two_dispatchers_is_one_line_per_hook(
    caplog: pytest.LogCaptureFixture,
):
    sessions = [world({})[1] for _ in range(2)]  # two dispatchers
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.hooks.dispatch"):
        for session in sessions:
            for hook in ("compose_nudge", "on_planned_scan"):
                got = session.run_targeted(hook, OWNER, wrong=1)  # the same kind on each hook
                assert got.reason == "bad_arguments"
            for hook in ("on_state_changed", "on_unload", "on_event"):  # known, not decision hooks
                assert session.run_targeted(hook, OWNER).reason == "not_open"
            assert session.run_targeted("no_such", OWNER).reason == "not_open"
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 2 + 3 + 1, lines
    for hook in ("compose_nudge", "on_planned_scan", "on_state_changed", "on_unload", "on_event"):
        assert sum(f"run_targeted {hook}:" in line for line in lines) == 1, hook
    assert sum("run_targeted no_such:" in line for line in lines) == 1  # the real name, always
    assert not any(" other" in line for line in lines)


def test_the_refusal_log_has_a_fixed_number_of_keys_and_then_one_summary(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(dispatch, "TARGETED_MAX_KEYS", 3)
    _, session = world({})
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.hooks.dispatch"):
        for n in range(10):  # ten different names, twice each
            session.run_targeted(f"made_up_{n}", OWNER)
            session.run_targeted(f"made_up_{n}", OWNER)
        session.run_targeted("compose_nudge", OWNER, wrong=1)  # a new key above the cap
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 3 + 1, lines  # the three keys, then ONE summary, however many more
    assert lines[-1] == "hooks: run_targeted: further refusals summarised"
    assert len(dispatch._targeted_logged) == 3  # the set cannot grow past the cap
