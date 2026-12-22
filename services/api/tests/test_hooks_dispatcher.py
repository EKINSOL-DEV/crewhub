"""CL-852 (S1): the hook dispatcher alone. Pure and in memory: no app, no database file, no
process. The two last tests keep the package honest: it imports nothing of the server, and only the plugin
loader calls it (they read the source files of the repository).

The threat model of the guards below: honest mistakes by our own builders and by plugin authors,
not hostile code."""

import ast
import json
import random
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.hooks import (
    Dispatcher,
    HookSpec,
    Kind,
    Mode,
    Observation,
    Priority,
    Refusal,
    Registration,
    Registry,
    Scope,
    hookimpl,
)
from crewhub_loops.hooks.dispatch import Outcome, Session
from crewhub_loops.hooks.errors import HookError, HookRegistrationError
from crewhub_loops.hooks.registry import Declaration, Route

GUARD = HookSpec("guard", Kind.VETO, args=("log",))
FIRST = HookSpec("first", Kind.VETO, args=("log",), result=str, firstresult=True)
NOTE = HookSpec("note", Kind.ISOLATE, args=("log",))
READ = HookSpec("read", Kind.COLLECT, args=("log",), result=str)
JOB = HookSpec("job", Kind.DEFERRED, args=("log",), scope=Scope.INSTALLATION)
SPECS = (GUARD, FIRST, NOTE, READ, JOB)


class Unit:
    """The caller's unit of work (a `Context`) on in-memory SQLite: the project's features, a
    savepoint, and one in-memory counter that a savepoint does not undo. `fail` makes the unit
    misbehave: `enter` (cannot isolate), `restore` (cannot undo), `swallow` (hides the failure)."""

    def __init__(self, on: dict[str, set[str]] | None = None, fail: str = "") -> None:
        self.connection = sqlite3.connect(":memory:", isolation_level=None)
        self.connection.execute("CREATE TABLE t (v TEXT)")
        self.counter = 0
        self.on = on or {}
        self.fail = fail
        self.reads: list[str] = []

    def enabled(self, project_id: str) -> set[str]:
        self.reads.append(project_id)
        return self.on[project_id]  # a project that is not listed cannot be read

    @contextmanager
    def isolated(self) -> Iterator[None]:
        if self.fail == "enter":
            raise RuntimeError("no savepoint here")
        snapshot = self.counter
        self.connection.execute("SAVEPOINT s")
        try:
            yield
        except BaseException:
            self.connection.execute("ROLLBACK TO s")
            self.connection.execute("RELEASE s")
            if self.fail == "restore":
                raise RuntimeError("cannot restore") from None
            self.counter = snapshot
            if self.fail == "swallow":
                return
            raise
        self.connection.execute("RELEASE s")

    def rows(self) -> list[str]:
        return [r[0] for r in self.connection.execute("SELECT v FROM t ORDER BY rowid")]


def setup(
    *regs: Registration, on: dict[str, set[str]] | None = None, unit: Unit | None = None
) -> tuple[Registry, Observation, Session]:
    registry = Registry(SPECS)
    registry.publish(regs)
    obs = Observation()
    d = Dispatcher(registry, obs)
    for spec in SPECS:
        d.set_mode(spec.name, Mode.EXECUTE)
    return registry, obs, d.session(unit or Unit(on))


def logger(spec: str, fid: str, label: str | None = None, **mark: Any) -> Callable[..., None]:
    @hookimpl(spec, **mark)
    def impl(log: list[str]) -> None:
        log.append(label or fid)

    impl.__qualname__ = impl.__name__ = label or f"{fid}_{spec}"
    return impl


def feature(fid: str, *impls: Callable[..., object], **kw: Any) -> Registration:
    return Registration(fid, tuple(impls), **kw)


# ---- registration -----------------------------------------------------------------------------


@hookimpl("guard")
async def _async_impl(log: list[str]) -> None: ...


class _AsyncCallable:
    async def __call__(self, log: list[str]) -> None: ...


_async_object = hookimpl("guard")(_AsyncCallable())


@hookimpl("guard")
def _extra_argument(log: list[str], nope: int) -> None: ...


@hookimpl("guard")
def _star_args(*log: object) -> None: ...


@hookimpl("nothing-like-this")
def _unknown_spec(log: list[str]) -> None: ...


@hookimpl("guard", wrapper=True)
def _a_wrapper(log: list[str]) -> Iterator[None]:
    yield


@hookimpl("guard", wrapper=True)
def _wrapper_that_returns(log: list[str]) -> None: ...


@hookimpl("guard", wrapper=True)
def _wrapper_with_two_yields(log: list[str]) -> Iterator[None]:
    yield
    yield


@hookimpl("guard")
def _generator_impl(log: list[str]) -> Iterator[None]:
    yield


@hookimpl("guard", priority=-99)  # type: ignore[arg-type]
def _unknown_priority(log: list[str]) -> None: ...


@hookimpl("guard", priority="tryfirst")  # type: ignore[arg-type]
def _priority_by_word(log: list[str]) -> None: ...


@hookimpl("guard", phase="early")  # type: ignore[arg-type]
def _phase_by_word(log: list[str]) -> None: ...


@hookimpl("guard", phase=3)
def _phase_for_a_plugin(log: list[str]) -> None: ...


@hookimpl(["guard"])  # type: ignore[arg-type]
def _spec_as_a_list(log: list[str]) -> None: ...


def _unmarked(log: list[str]) -> None: ...


_same = logger("guard", "a")


@pytest.mark.parametrize(
    ("regs", "why"),
    [
        ((feature("a", _unmarked),), "not marked"),
        ((feature("a", _unknown_spec),), "no hook named"),
        ((feature("a", _spec_as_a_list),), "no hook named"),
        ((feature("a", _extra_argument),), "not an argument"),
        ((feature("a", _star_args),), "named arguments only"),
        ((feature("a", _async_impl),), "synchronous"),
        ((feature("a", _async_object),), "synchronous"),
        ((feature("a", _generator_impl),), "only for a wrapper"),
        ((feature("a", _a_wrapper),), "only the core"),
        ((feature("a", _wrapper_that_returns, core=True),), "generator with one yield"),
        ((feature("a", _wrapper_with_two_yields, core=True),), "generator with one yield"),
        ((feature("a", _unknown_priority),), "tryfirst, normal or trylast"),
        ((feature("a", _priority_by_word),), "tryfirst, normal or trylast"),
        ((feature("a", _phase_by_word),), "whole number"),
        ((feature("a", _phase_for_a_plugin),), "only the core's own registration sets a phase"),
        ((feature("a", _same, _same),), "twice"),
        ((feature("a"), feature("a")), "registered twice"),
    ],
)
def test_registration_refuses_what_cannot_be_dispatched(
    regs: tuple[Registration, ...], why: str
) -> None:
    registry = Registry(SPECS)
    with pytest.raises(HookRegistrationError, match=why):
        registry.publish(regs)
    assert registry.table.impls == {}


def test_a_failed_publish_keeps_the_live_registry_and_the_table_is_read_only() -> None:
    registry = Registry(SPECS)
    good = registry.publish([feature("a", logger("guard", "a"))])
    before = registry.describe_installed()
    with pytest.raises(HookRegistrationError):
        registry.publish([feature("b", logger("guard", "b")), feature("c", _unmarked)])
    assert registry.table is good
    assert registry.describe_installed() == before
    with pytest.raises(TypeError):
        registry.table.impls["guard"] = ()  # type: ignore[index]
    with pytest.raises(TypeError):
        Registry(SPECS).table.impls["guard"] = ()  # type: ignore[index]  # also the empty one
    registry.publish([feature("b", logger("guard", "b"))])
    assert [i.feature_id for i in registry.table.impls["guard"]] == ["b"]  # replaced whole


def test_the_rank_comes_from_the_caller_and_declarations_are_plain_data() -> None:
    registry = Registry(SPECS)
    for bad in (-1, True, "1"):
        with pytest.raises(HookRegistrationError, match="rank is 0 or more"):
            registry.publish([feature("a", rank=bad)])  # type: ignore[arg-type]
    for kind in ("web", "route"):  # a route is no declaration kind: it is its own inventory
        with pytest.raises(HookRegistrationError, match="not declarable"):
            registry.publish([feature("a", declared=(Declaration(kind, "GET /x"),))])
    with pytest.raises(HookRegistrationError, match="twice"):
        registry.publish([feature("a", declared=(Declaration("on_unload", "x"),) * 2)])
    for bad_routes in (("GET /x",), (Route("", "/x"),), (Route("GET", 5),)):  # type: ignore[arg-type]
        with pytest.raises(HookRegistrationError) as refused:
            registry.publish([feature("a", routes=bad_routes)])  # type: ignore[arg-type]
        assert refused.value.feature_id == "a"
    registry.publish(
        [
            feature(
                "b",
                rank=2,
                declared=(Declaration("on_unload", "undo 1"),),
                # CL-858: a route is an inventory entry, not a declaration kind; one twice is fine
                routes=(Route("POST", "/x"), Route("GET", "/x"), Route("GET", "/x")),
            )
        ]
    )
    installed = registry.describe_installed()
    assert installed["declared"] == [
        {"feature": "b", "kind": "on_unload", "name": "undo 1", "spec": "on_unload"}
    ]
    assert installed["routes"] == [
        {"feature": "b", "method": method, "path": "/x"} for method in ("GET", "GET", "POST")
    ]


# ---- order, wrappers, filter ------------------------------------------------------------------


def test_the_order_is_total_and_does_not_depend_on_registration_order() -> None:
    regs = [
        feature("zeta", logger("guard", "zeta")),
        feature("alpha", logger("guard", "alpha"), rank=1),
        feature("mid", logger("guard", "mid", priority=Priority.TRYLAST)),
        feature("first", logger("guard", "first", priority=Priority.TRYFIRST)),
        feature("core-early", logger("guard", "core-early", phase=-1), core=True),
        # a full tie on phase, rank and priority: the feature ID decides, then the function name
        feature("tie-b", logger("guard", "tie-b")),
        feature("tie-a", logger("guard", "tie-a")),
        feature("pair", logger("guard", "pair", "p2"), logger("guard", "pair", "p1")),
    ]
    rng = random.Random(7)
    seen = set()
    for _ in range(40):
        rng.shuffle(regs)
        log: list[str] = []
        on = {"p": {r.feature_id for r in regs}}
        _, _, session = setup(*regs, on=on)
        session.call("guard", project_id="p", log=log)
        seen.add(tuple(log))
    assert seen == {("core-early", "first", "p1", "p2", "tie-a", "tie-b", "zeta", "mid", "alpha")}


def test_a_wrapper_surrounds_the_call_and_cannot_swallow_or_replace_a_veto() -> None:
    seen: list[object] = []

    @hookimpl("guard", wrapper=True, phase=1)
    def watch(log: list[str]) -> Iterator[Outcome]:
        log.append("in")
        try:
            outcome = yield  # type: ignore[misc]
        except Refusal:
            seen.append("refused")
            return  # tries to swallow it
        seen.append(outcome.called)
        log.append("out")

    @hookimpl("guard", wrapper=True, phase=2)
    def replace(log: list[str]) -> Iterator[None]:
        try:
            yield
        except Refusal:
            raise RuntimeError("a different error") from None

    @hookimpl("guard", wrapper=True, phase=-1)
    def outer(log: list[str]) -> Iterator[None]:
        try:
            yield
        finally:
            seen.append("outer-ended")

    @hookimpl("guard", wrapper=True, phase=3)
    def breaks_on_the_way_out(log: list[str]) -> Iterator[None]:
        yield
        raise RuntimeError("late failure")

    ok: list[str] = []
    _, _, session = setup(
        feature("core", watch, core=True), feature("a", logger("guard", "a")), on={"p": {"a"}}
    )
    session.call("guard", project_id="p", log=ok)
    assert ok == ["in", "a", "out"]
    assert seen == [("a",)]

    @hookimpl("guard")
    def no(log: list[str]) -> None:
        raise Refusal("held")

    wrappers = feature("core", watch, replace, outer, core=True)
    _, _, session = setup(wrappers, feature("a", no), on={"p": {"a"}})
    with pytest.raises(Refusal):  # neither the swallowing nor the replacing wrapper changes it
        session.call("guard", project_id="p", log=[])
    assert seen[-2:] == ["refused", "outer-ended"]  # every started wrapper ended

    seen.clear()
    late = feature("core", outer, breaks_on_the_way_out, core=True)
    _, _, session = setup(late, feature("a", logger("guard", "a")), on={"p": {"a"}})
    with pytest.raises(RuntimeError, match="late failure"):
        session.call("guard", project_id="p", log=[])
    assert seen == ["outer-ended"]  # the outer wrapper was ended although an inner one failed


def test_a_wrapper_that_yields_twice_at_call_time_is_an_error_that_never_replaces_a_veto() -> None:
    @hookimpl("guard", wrapper=True)
    def loops(log: list[str]) -> Iterator[None]:  # one yield instruction, run twice
        for _ in range(2):
            yield

    @hookimpl("guard")
    def no(log: list[str]) -> None:
        raise Refusal("held")

    _, _, session = setup(
        feature("core", loops, core=True), feature("a", logger("guard", "a")), on={"p": {"a"}}
    )
    with pytest.raises(HookError, match="yields once"):
        session.call("guard", project_id="p", log=[])
    _, _, session = setup(feature("core", loops, core=True), feature("a", no), on={"p": {"a"}})
    with pytest.raises(Refusal):
        session.call("guard", project_id="p", log=[])


def test_a_disabled_feature_is_never_called_and_a_project_that_cannot_be_read_fails_closed() -> (
    None
):
    log: list[str] = []
    entered: list[str] = []

    @hookimpl("guard", wrapper=True)
    def watch(log: list[str]) -> Iterator[None]:
        entered.append("wrapper")
        yield

    registry = Registry(SPECS)
    registry.publish(
        [
            feature("on", logger("guard", "on"), logger("job", "on")),
            feature("off", logger("guard", "off"), logger("job", "off")),
            feature("core", logger("guard", "core"), watch, core=True),
        ]
    )
    unit = Unit({"p": {"on"}})
    d = Dispatcher(registry)
    d.set_mode("guard", Mode.EXECUTE)
    session = d.session(unit)
    session.call("guard", project_id="p", log=log)
    session.call("guard", project_id="p", log=log)
    assert log == ["core", "on", "core", "on"]  # never "off"; "core" is always on
    assert entered == ["wrapper", "wrapper"]
    assert unit.reads == ["p"]  # resolved once per session
    with pytest.raises(HookError, match="could not be read"):
        session.call("guard", project_id="broken", log=log)
    assert entered == ["wrapper", "wrapper"]  # no wrapper is entered when the filter cannot run
    with pytest.raises(HookError, match="called for a project"):
        session.call("guard", log=log)
    d.set_mode("guard", Mode.OBSERVE)  # observing: the same failures are counted, not raised
    assert d.session(unit).call("guard", project_id="broken", log=log).observed
    assert d.session(unit).call("guard", log=log).observed
    assert d.observation.errors == 2


# ---- failure policy per kind ------------------------------------------------------------------


def test_a_veto_reaches_the_caller_unchanged_and_stops_what_comes_after() -> None:
    @hookimpl("guard")
    def refuse(log: list[str]) -> None:
        raise Refusal("held")

    @hookimpl("guard")
    def crash(log: list[str]) -> None:
        raise ValueError("bug")

    after: list[str] = []
    for raising, kind in ((refuse, Refusal), (crash, ValueError)):
        _, _, session = setup(
            feature("a", raising),
            feature("b", logger("guard", "b"), rank=1),
            on={"p": {"a", "b"}},
        )
        with pytest.raises(kind):
            session.call("guard", project_id="p", log=after)
        assert session.vetoer == "a"  # the exception is unchanged; the session says whose it was
    assert after == []  # `b` runs after `a` and never ran


def test_firstresult_a_wrong_result_and_an_unawaited_coroutine_are_refused() -> None:
    @hookimpl("first")
    def one(log: list[str]) -> str:
        log.append("one")
        return "yes"

    @hookimpl("first")
    def two(log: list[str]) -> str:
        log.append("two")
        return "no"

    @hookimpl("first")
    def silent(log: list[str]) -> None:
        log.append("silent")

    @hookimpl("first")
    def wrong(log: list[str]) -> int:
        return 3

    log: list[str] = []
    on = {"p": {"a", "b", "c"}}
    _, _, session = setup(feature("a", silent), feature("b", one), feature("c", two), on=on)
    out = session.call("first", project_id="p", log=log)
    assert (out.values, log) == (("yes",), ["silent", "one"])
    _, _, session = setup(feature("a", wrong), on={"p": {"a"}})
    with pytest.raises(HookError, match="returned a int"):
        session.call("first", project_id="p", log=[])

    async def helper() -> None: ...

    @hookimpl("guard")
    def returns_a_coroutine(log: list[str]) -> Any:
        return helper()  # a plain function the registry cannot see is async

    @hookimpl("guard")
    def answers_a_hook_without_answers(log: list[str]) -> Any:
        return "an answer"

    for bad, why in ((returns_a_coroutine, "awaitable"), (answers_a_hook_without_answers, "str")):
        _, _, session = setup(feature("a", bad), on={"p": {"a"}})
        with pytest.raises(HookError, match=why):  # a veto that does not answer cleanly is refused
            session.call("guard", project_id="p", log=[])


def test_an_isolated_failure_rolls_back_its_savepoint_and_its_bookkeeping_and_the_next_one_runs() -> (
    None
):
    unit = Unit({"p": {"a", "b", "c"}})

    @hookimpl("note")
    def broken(log: list[str]) -> None:
        unit.connection.execute("INSERT INTO t VALUES ('broken')")
        unit.counter += 10
        raise RuntimeError("secret text of a person")

    @hookimpl("note")
    def declines(log: list[str]) -> None:
        unit.counter += 100
        raise Refusal("no")

    @hookimpl("note")
    def fine(log: list[str]) -> None:
        unit.connection.execute("INSERT INTO t VALUES ('fine')")
        unit.counter += 1
        log.append("fine")

    regs = (
        feature("a", broken),
        feature("b", declines, rank=1),
        feature("c", fine, rank=2),
    )
    _, obs, session = setup(*regs, unit=unit)
    out = session.call("note", project_id="p", log=[])
    assert unit.rows() == ["fine"] and unit.counter == 1  # the failures left nothing behind
    assert [(f.kind, f.error) for f in out.failures] == [
        ("crash", "RuntimeError"),
        ("refusal", "Refusal"),
    ]
    assert out.degraded and out.called == ("c",)
    assert [r.kind for r in obs.failures] == ["crash", "refusal"]
    assert obs.failures[0].project_id == "p"
    assert "secret" not in repr(obs.snapshot())  # the class name only, never the text

    # the unit itself failing is not the implementation's failure: it stops, and nothing runs after
    for fail in ("enter", "restore", "swallow"):
        ran: list[str] = []
        failing = Unit({"p": {"a", "c"}}, fail=fail)
        _, _, session = setup(feature("a", broken), feature("c", fine, rank=1), unit=failing)
        with pytest.raises(HookError, match="unit of work"):
            session.call("note", project_id="p", log=ran)
        assert ran == [], fail  # the second implementation never ran


def test_a_failing_read_is_left_out_and_the_answer_says_it_is_degraded() -> None:
    @hookimpl("read")
    def good(log: list[str]) -> str:
        return "A"

    @hookimpl("read")
    def bad(log: list[str]) -> str:
        raise RuntimeError

    @hookimpl("read")
    def wrong_type(log: list[str]) -> int:
        return 1

    @hookimpl("read", priority=Priority.TRYLAST)
    def also_good(log: list[str]) -> str:
        return "C"

    _, _, session = setup(
        feature("a", good),
        feature("b", bad),
        feature("c", wrong_type),
        feature("d", also_good),
        on={"p": {"a", "b", "c", "d"}},
    )
    out = session.call("read", project_id="p", log=[])
    assert out.values == ("A", "C") and out.degraded
    assert sorted(f.feature_id for f in out.failures) == ["b", "c"]


# ---- observation ------------------------------------------------------------------------------


def test_observing_calls_nothing_records_who_would_run_and_a_broken_record_never_raises() -> None:
    log: list[str] = []
    registry = Registry(SPECS)
    registry.publish(
        [feature("a", logger("guard", "a"), logger("job", "a")), feature("b", logger("guard", "b"))]
    )
    d = Dispatcher(registry)  # no recorder given: the dispatcher keeps its own, it never discards
    unit = Unit({"p": {"a"}})
    assert d.mode("guard") is Mode.OBSERVE  # the default
    out = d.session(unit).call("guard", project_id="p", log=log)
    d.session(unit).call("guard", project_id="p", log=log)
    d.session(unit).call("job", log=log)  # an installation hook: every feature that registered
    assert log == [] and out == Outcome(observed=True)
    assert d.observation.snapshot()["calls"] == {("guard", "a", "p"): 2, ("job", "a", None): 1}
    # a call that does not fit the hook is counted too, never raised, while observing
    assert d.session(unit).call("guard", project_id="p", wrong=1).observed
    assert d.observation.errors == 1
    d.set_mode("job", "execute")  # type: ignore[arg-type]  # a word is read through the enum
    assert d.mode("job") is Mode.EXECUTE
    with pytest.raises(HookError, match="deferred"):
        d.session(unit).call("job", log=log)
    with pytest.raises(ValueError, match="bogus"):
        d.set_mode("job", "bogus")  # type: ignore[arg-type]

    class Broken(Observation):
        def would_call(self, spec: str, feature_id: str, project_id: str | None) -> None:
            raise RuntimeError("disk full")

    d2 = Dispatcher(registry, Broken())
    assert d2.session(unit).call("guard", project_id="p", log=log).observed  # no exception
    assert d2.observation.errors == 1
    with pytest.raises(HookError, match="no hook named"):
        d2.set_mode("nope", Mode.EXECUTE)


def test_the_registry_describes_itself_as_plain_data_and_a_spec_reads_its_words() -> None:
    registry = Registry(SPECS)
    registry.publish([feature("a", logger("guard", "a", priority=Priority.TRYFIRST))])
    data = registry.describe_installed()
    assert json.loads(json.dumps(data)) == data  # plain, and stable for a generated page
    api = registry.describe_api()
    assert [s["name"] for s in api["specs"]] == ["first", "guard", "job", "note", "read"]
    assert data["impls"] == [
        {
            "spec": "guard",
            "feature": "a",
            "name": registry.table.impls["guard"][0].name,
            "priority": "tryfirst",
            "phase": 0,
            "rank": 0,
            "wrapper": False,
            "core": False,
        }
    ]
    # a word where an enum belongs is read through the enum, never compared with `is`
    assert HookSpec("x", "veto").kind is Kind.VETO  # type: ignore[arg-type]
    assert HookSpec("x", Kind.VETO, scope="installation").scope is Scope.INSTALLATION  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        HookSpec("x", "bogus")  # type: ignore[arg-type]
    for reserved in ("project_id", "spec_name", "self"):  # the names of `Session.call`
        with pytest.raises(ValueError, match="names of the call"):
            HookSpec("x", Kind.VETO, args=(reserved,))


# ---- the package keeps to itself --------------------------------------------------------------

SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
HOOKS = SRC / "hooks"
TOP = ["crewhub_loops"]  # the package every import below is resolved against


def _named(source: bytes | str, package: list[str] | None) -> Iterator[list[str]]:
    """The dotted names (as parts) that the imports of a source name: `import a.b`, `from a import
    b` (both `a` and `a.b`), and a relative form resolved against the importing file's `package`
    (None for a file outside crewhub_loops, whose relative imports cannot name it)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")
        elif isinstance(node, ast.ImportFrom):
            module = node.module.split(".") if node.module else []
            if node.level:
                if package is None:
                    continue
                keep = len(package) - (node.level - 1)
                base = ["<above the package>"] if keep < 0 else [*package[:keep], *module]
            else:
                base = module
            yield base
            for alias in node.names:
                yield [*base, alias.name]


def test_the_hooks_package_imports_nothing_of_the_server() -> None:
    """Read from the files, not from a convention: no import of `api`, `domain`, `plugins` or any
    other part of crewhub_loops, and none that leaves the package, in every file under `hooks/`
    (sub-packages too). Calling `importlib` with a string is out of the threat model."""
    files = sorted(HOOKS.rglob("*.py"))
    assert len(files) >= 6
    for path in files:
        package = list(path.parent.relative_to(SRC.parent).parts)
        for parts in _named(path.read_text(), package):
            if parts[0] == "crewhub_loops" or parts[0].startswith("<"):
                assert parts[:2] == ["crewhub_loops", "hooks"] and len(parts) >= 2, (path, parts)


BIG = 200_000  # bytes: parsing one 968 KB client file alone takes about 230 ms (the 50 ms rule)
KEY = "HOOKS_SERVICE_KEY"  # the constant of `hook_load`; its value is "hooks"
SERVER_PLUGINS = "services/api/src/crewhub_loops/plugins"
LOADER_HELPERS = {
    f"{SERVER_PLUGINS}/hook_load.py",
    f"{SERVER_PLUGINS}/sdk1_adapter.py",
    f"{SERVER_PLUGINS}/contributions.py",
}
# CL-859 W3e-2a (the coordinator's word): the shadow's setup is the ONE file outside the loader that
# opens a session, and only to ask a built-in through `run_targeted` on a READER (see
# `test_the_shadow_setup_asks_only_through_run_targeted_on_a_reader`).
SHADOW_SETUP = "services/api/src/crewhub_loops/watchdog/shadow_setup.py"
# The bundled decision packages name only hookimpl and their views. Their package tests pin
# the exact imports of each of these files.
BUNDLED_BUILT_IN_FILES = {
    "plugins/automations/plugin.py",
    "plugins/release-report/plugin.py",
    "plugins/watchdog-nudge/plugin.py",
    "plugins/watchdog-nudge/decide.py",
}


def _imports(source: bytes, package: list[str] | None, wanted: list[str]) -> bool:
    """Parse the WHOLE file and look at every import for the dotted path `wanted`. A file that
    does not parse raises `SyntaxError`: the scan fails closed, it never skips a file.

    One exception, a deliberate one (the threat model is honest mistakes): a file OUTSIDE the
    server over BIG bytes is not parsed. The only one is the command-line client, which never runs
    inside the server, and a relative import there cannot name the package. It gets a text check,
    too wide on purpose. A server file over BIG bytes is parsed whole, however slow: it flags
    itself."""
    if len(source) > BIG and package is None:  # out of the threat model: the CLI client, see above
        return _near(source, b"crewhub_loops", wanted[-1].encode())
    return any(parts[: len(wanted)] == wanted for parts in _named(source, package))


def _calls_hooks(source: bytes, package: list[str] | None) -> bool:
    return _imports(source, package, ["crewhub_loops", "hooks"])


def _has_key_word(data: bytes) -> bool:  # cheap: only then parse
    return b'"hooks"' in data or b"'hooks'" in data or KEY.encode() in data


def _near(source: bytes, first: bytes, second: bytes, within: int = 400) -> bool:
    """`second` within `within` bytes after an occurrence of `first` (a text check, no parsing)."""
    at = source.find(first)
    while at != -1:
        if second in source[at : at + len(first) + within]:
            return True
        at = source.find(first, at + 1)
    return False


def _is_key(node: ast.AST) -> bool:
    return (
        (isinstance(node, ast.Constant) and node.value == "hooks")
        or (isinstance(node, ast.Name) and node.id == KEY)
        or (isinstance(node, ast.Attribute) and node.attr == KEY)
    )


def _keyed(source: bytes) -> bool:
    """The dispatcher's key (the word `hooks` or the constant) used as a subscript or as the first
    argument of `.get` / `.pop` / `.setdefault`, whatever the object is called (`svc = state.services`
    then `svc["hooks"]` counts)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and _is_key(node.slice):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("get", "pop", "setdefault")
            and node.args
            and _is_key(node.args[0])
        ):
            return True
    return False


def _dispatches(source: bytes) -> list[str]:
    """The `.session(...)`, `.call(...)`, `.commands(...)` and `.execute(...)` calls of a source: how
    a dispatcher is used, and how a feature's command is run."""
    return [
        f"line {n.lineno}: .{n.func.attr}("
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("session", "call", "commands", "execute")
    ]


def test_only_the_plugin_loaders_helpers_import_the_hooks_package() -> None:
    """Every import that names the package (each file that holds the word is parsed whole), in the
    server, the plugins and the clients: absolute, aliased, over several lines, and relative forms
    resolved against the importing file. Calling `importlib` with a string is out of the threat
    model."""
    # the scan itself, on invented sources: what it must catch and what it must leave alone
    multi_line = b"from crewhub_loops import (\n    domain,\n    hooks as h,\n)\n"
    assert _calls_hooks(multi_line, None)
    assert _calls_hooks(b"import crewhub_loops.hooks.spec as s\n", None)
    assert _calls_hooks(b"def f():\n    from crewhub_loops.hooks import Registry\n", None)
    assert _calls_hooks(b"from .. import hooks\n", ["crewhub_loops", "domain"])
    assert _calls_hooks(b"from ..hooks.spec import Kind\n", ["crewhub_loops", "domain"])
    assert _calls_hooks(b"from . import hooks\n", TOP)
    assert not _calls_hooks(
        b"from .hooks import x\n", ["git"]
    )  # a plugin's own module of that name
    assert not _calls_hooks(b"from crewhub_loops import domain\nhooks = []\n", None)
    # a comment inside the bracket, and a file that does not parse (a failure, never a skip)
    assert _calls_hooks(
        b"from crewhub_loops.hooks import (\n    Dispatcher,  # session(ctx)\n)\n", None
    )
    with pytest.raises(SyntaxError):
        _calls_hooks(b"from crewhub_loops.hooks import (\n", None)
    # a server file over BIG bytes is parsed whole; outside the server, the text
    assert _calls_hooks(b"#" * BIG + b"\nfrom ..hooks import X\n", ["crewhub_loops", "domain"])
    assert _calls_hooks(b"#" * BIG + b"\nfrom . import (\n hooks,\n)\n", TOP)
    assert _calls_hooks(b"#" * BIG + b"\nfrom crewhub_loops import (\n  hooks,\n)\n", None)
    assert not _calls_hooks(b"#" * BIG + b"\nimport os\nhooks = 1\n", None)
    # the loader's helper module: importable by `loader.py` only, by any spelling
    loader = ["crewhub_loops", "plugins", "hook_load"]
    assert _imports(b"from crewhub_loops.plugins import hook_load\n", None, loader)
    assert _imports(b"from crewhub_loops.plugins.hook_load import load\n", None, loader)
    assert _imports(b"from ..plugins import hook_load as h\n", ["crewhub_loops", "api"], loader)
    assert _imports(b"from . import hook_load\n", ["crewhub_loops", "plugins"], loader)
    assert not _imports(b"from crewhub_loops.plugins import loader\n", None, loader)
    # the dispatcher's key, by whatever name the services are held, and a dispatch call
    assert _keyed(b'def f(state):\n    svc = state.services\n    return svc["hooks"].session(c)\n')
    assert _keyed(b"def f(state):\n    return state.services.get('hooks')\n")
    assert _keyed(b"x = a.b[hook_load.HOOKS_SERVICE_KEY]\n")
    assert _keyed(b"x = a.pop(HOOKS_SERVICE_KEY, None)\n")
    assert not _keyed(b'x = state.services["plugins"]\ny = {"hooks": 1}\n')
    assert _dispatches(b"def f(s):\n    return s.session(ctx).call('x')\n") != []
    assert _dispatches(b"def f(s):\n    return s.list()\n") == []
    assert _dispatches(b"def f(s):\n    return s.commands('a', x, 'p').execute('audit.record')\n")
    assert len(_dispatches(b"def f(c):\n    c.commands('a', x, 'p')\n    c.execute('x')\n")) == 2
    root = SRC.parents[3]
    callers: set[str] = set()
    helper_importers: set[str] = set()
    keyed: set[str] = set()
    for top in (SRC, root / "plugins", root / "clients"):
        for path in top.rglob("*.py"):
            if HOOKS in path.parents:
                continue
            data = path.read_bytes()
            wants = (
                b"hooks" in data,
                b"hook_load" in data,
                (len(data) <= BIG or top == SRC) and _has_key_word(data),
            )
            if not any(wants):
                continue  # most files: nothing to parse
            name = str(path.relative_to(root))
            package = list(path.parent.relative_to(SRC.parent).parts) if top == SRC else None
            if wants[0] and _calls_hooks(data, package):
                callers.add(name)
            if wants[1] and _imports(data, package, loader):
                helper_importers.add(name)
            if wants[2] and _keyed(data):
                keyed.add(name)
    # S2: three files import the package, and that is the whole list. `hook_load.py` is the plugin
    # loader's SDK 2 half; `contributions.py` reads what a plugin contributes (both SDKs);
    # `sdk1_adapter.py` writes down an SDK 1 plugin's undos. No
    # domain, route, client or other plugin file imports it, and `loader.py` holds no import of it
    # (it cannot re-export a `Dispatcher`).
    # The offline projection imports the four immutable shapes only. It never opens a
    # dispatcher session or invokes a hook itself.
    projector = f"{SERVER_PLUGINS}/automation_compare.py"
    source = (root / projector).read_bytes()
    names = {
        ".".join(parts[2:])
        for parts in _named(source, [*TOP, "plugins"])
        if parts[:2] == ["crewhub_loops", "hooks"]
    }
    assert names == {
        "nudge_views",
        "nudge_views.AutomationAction",
        "nudge_views.AutomationRule",
        "nudge_views.AutomationFacts",
        "nudge_views.AutomationDecision",
    }
    assert not _dispatches(source) and b"run_targeted" not in source
    assert callers == LOADER_HELPERS | BUNDLED_BUILT_IN_FILES | {SHADOW_SETUP, projector}
    # `hook_load.py` is imported by `loader.py` alone
    assert helper_importers == {f"{SERVER_PLUGINS}/loader.py"}
    # the dispatcher sits in `state.services`: only the helpers name the key, by any object
    assert keyed <= LOADER_HELPERS | {SHADOW_SETUP}
    # and nothing in the three files opens a session or calls a hook: no request path dispatches
    for file in ("hook_load.py", "sdk1_adapter.py", "contributions.py", "loader.py"):
        assert _dispatches((SRC / "plugins" / file).read_bytes()) == [], file
    from crewhub_loops.plugins import loader as loader_module

    leaked = [
        n
        for n, v in vars(loader_module).items()
        if getattr(v, "__module__", "").startswith("crewhub_loops.hooks")
    ]
    assert leaked == []  # a hook object the loader holds is one another module could import


def test_the_shadow_setup_asks_only_through_run_targeted_on_a_reader() -> None:
    """The one non-loader file that dispatches (the coordinator's word): of every dispatcher method
    it calls exactly `session` (once, to build the unit of work) and `run_targeted`; its unit of
    work is a `ReaderContext`, and a session of that refuses to write."""
    from types import SimpleNamespace

    from crewhub_loops.domain.feature_enablement import ReaderContext
    from crewhub_loops.hooks.commands import CommandRefused
    from crewhub_loops.hooks.specs import SPECS
    from crewhub_loops.watchdog import shadow_setup

    # derived, never listed by hand: a method added to either class counts by itself
    dispatcher_methods = {
        name
        for cls in (Dispatcher, Session)
        for name in dir(cls)
        if not name.startswith("_") and callable(getattr(cls, name))
    }
    assert {"session", "run_targeted", "write", "commands", "call"} <= dispatcher_methods
    from crewhub_loops.plugins.hook_load import HOOKS_SERVICE_KEY

    assert shadow_setup.SERVICE_KEY == HOOKS_SERVICE_KEY  # it names the key by value
    path = SRC / "watchdog" / "shadow_setup.py"
    tree = ast.parse(path.read_bytes())
    # every USE of a dispatcher method's name, a call or a reference (`call = session.call` is the
    # same reach as `session.call()`): not only the attribute of a Call
    # (`mode` is also the plain data field `cfg.mode`: for that one name only a CALL counts)
    nodes = list(ast.walk(tree))
    called = sorted(
        [
            n.attr
            for n in nodes
            if isinstance(n, ast.Attribute) and n.attr in dispatcher_methods - {"mode"}
        ]
        + [
            n.func.attr
            for n in nodes
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "mode"
        ]
    )
    assert called == ["run_targeted", "session"]
    # every spelling of a name: a bare name, an attribute (`tx.write_tx`), an imported name or
    # its alias, and a module imported whole (`import ...domain.tx`)
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Attribute):
            names.add(n.attr)
        elif isinstance(n, ast.ImportFrom):
            names |= {a.name for a in n.names} | {a.asname for a in n.names if a.asname}
            names |= set((n.module or "").split("."))
        elif isinstance(n, ast.Import):
            for a in n.names:
                names |= set(a.name.split(".")) | ({a.asname} if a.asname else set())
    assert "ReaderContext" in names
    assert not names & {"TxContext", "write_tx", "Tx", "tx", "hook_commands"}
    state = SimpleNamespace(db=None, feature_states=None)
    session = shadow_setup.reader_session(Dispatcher(Registry(SPECS)), state, object())
    assert isinstance(session._ctx, ReaderContext)
    with pytest.raises(CommandRefused):
        session.write()
