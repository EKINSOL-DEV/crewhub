"""CL-852 (S1): the hook dispatcher alone. Pure and in memory: no app, no file, no process. The
two last tests keep the package honest: it imports nothing of the server, and nothing calls it."""

import ast
import itertools
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.hooks import (
    Dispatcher,
    HookError,
    HookRegistrationError,
    HookSpec,
    Kind,
    Mode,
    Observation,
    Outcome,
    Priority,
    Refusal,
    Registration,
    Registry,
    Scope,
    hookimpl,
)

GUARD = HookSpec("guard", Kind.VETO, args=("log",))
FIRST = HookSpec("first", Kind.VETO, args=("log",), result=str, firstresult=True)
NOTE = HookSpec("note", Kind.ISOLATE, args=("log",))
READ = HookSpec("read", Kind.COLLECT, args=("log",), result=str)
JOB = HookSpec("job", Kind.DEFERRED, args=("log",), scope=Scope.INSTALLATION)
SPECS = (GUARD, FIRST, NOTE, READ, JOB)


class Unit:
    """A unit of work on in-memory SQLite: a savepoint and one in-memory counter to restore."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("CREATE TABLE t (v TEXT)")
        self.counter = 0

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        self.conn.execute("SAVEPOINT s")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK TO s")
            self.conn.execute("RELEASE s")
            raise
        self.conn.execute("RELEASE s")

    def snapshot(self) -> int:
        return self.counter

    def restore(self, snapshot: object) -> None:
        assert isinstance(snapshot, int)
        self.counter = snapshot

    def rows(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT v FROM t ORDER BY rowid")]


def setup(
    *regs: Registration, on: dict[str, set[str]] | None = None, unit: Unit | None = None
) -> tuple[Registry, Observation, Any]:
    registry = Registry(SPECS)
    registry.publish(regs)
    obs = Observation()
    enabled = on if on is not None else {}
    d = Dispatcher(registry, lambda project: enabled[project], obs)
    for spec in SPECS:
        d.set_mode(spec.name, Mode.EXECUTE)
    return registry, obs, d.session(unit)


_names = itertools.count()


def logger(spec: str, fid: str, **mark: Any) -> Callable[..., None]:
    @hookimpl(spec, **mark)
    def impl(log: list[str]) -> None:
        log.append(fid)

    impl.__qualname__ = impl.__name__ = f"{fid}_{spec}_{next(_names)}"  # one name per function
    return impl


def feature(fid: str, *impls: Callable[..., object], **kw: Any) -> Registration:
    return Registration(fid, tuple(impls), **kw)


# ---- registration -----------------------------------------------------------------------------


@hookimpl("guard")
async def _async_impl(log: list[str]) -> None: ...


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


@hookimpl("guard")
def _generator_impl(log: list[str]) -> Iterator[None]:
    yield


def _unmarked(log: list[str]) -> None: ...


_same = logger("guard", "a")


@pytest.mark.parametrize(
    ("regs", "why"),
    [
        ((feature("a", _unmarked),), "not marked"),
        ((feature("a", _unknown_spec),), "no hook named"),
        ((feature("a", _extra_argument),), "not an argument"),
        ((feature("a", _star_args),), "named arguments only"),
        ((feature("a", _async_impl),), "synchronous"),
        ((feature("a", _generator_impl),), "only for a wrapper"),
        ((feature("a", _a_wrapper),), "only the core"),
        ((feature("a", _wrapper_that_returns, core=True),), "generator with one yield"),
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


def test_a_failed_publish_keeps_the_live_registry() -> None:
    registry = Registry(SPECS)
    good = registry.publish([feature("a", logger("guard", "a"))])
    before = registry.describe()
    with pytest.raises(HookRegistrationError):
        registry.publish([feature("b", logger("guard", "b")), feature("c", _unmarked)])
    assert registry.table is good
    assert registry.describe() == before
    registry.publish([feature("b", logger("guard", "b"))])
    assert [i.feature_id for i in registry.table.impls["guard"]] == ["b"]  # replaced whole


def test_a_cycle_of_requirements_is_refused_and_an_unregistered_one_is_not_a_node() -> None:
    registry = Registry(SPECS)
    with pytest.raises(HookRegistrationError, match="cycle: a -> b -> a"):
        registry.publish([feature("a", requires=("b",)), feature("b", requires=("a",))])
    table = registry.publish([feature("a", requires=("builtin",))])
    assert table.ranks == {"a": 0}


# ---- order, wrappers, filter ------------------------------------------------------------------


def test_the_order_is_total_and_does_not_depend_on_registration_order() -> None:
    def regs() -> list[Registration]:
        return [
            feature("zeta", logger("guard", "zeta")),
            feature(
                "alpha",
                logger("guard", "alpha"),
                logger("guard", "alpha-early", phase=-1),
                requires=("zeta",),
            ),
            feature("mid", logger("guard", "mid", priority=Priority.TRYLAST)),
            feature("first", logger("guard", "first", priority=Priority.TRYFIRST)),
        ]

    seen = set()
    for perm in itertools.permutations(regs()):
        log: list[str] = []
        _, _, session = setup(*perm, on={"p": {"zeta", "alpha", "mid", "first"}})
        session.call("guard", project_id="p", log=log)
        seen.add(tuple(log))
    assert seen == {("alpha-early", "first", "zeta", "mid", "alpha")}


def test_a_wrapper_surrounds_the_call_and_cannot_swallow_a_veto_or_change_the_result() -> None:
    seen: list[object] = []

    @hookimpl("guard", wrapper=True)
    def watch(log: list[str]) -> Iterator[Outcome]:
        log.append("in")
        try:
            outcome = yield  # type: ignore[misc]
        except Refusal:
            seen.append("refused")
            return  # tries to swallow it
        seen.append(outcome.called)
        log.append("out")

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

    _, _, session = setup(feature("core", watch, core=True), feature("a", no), on={"p": {"a"}})
    with pytest.raises(Refusal):
        session.call("guard", project_id="p", log=[])
    assert seen[-1] == "refused"


def test_a_disabled_feature_is_never_called_and_a_project_that_cannot_be_read_fails_closed() -> (
    None
):
    log: list[str] = []
    reads: list[str] = []
    registry = Registry(SPECS)
    registry.publish(
        [
            feature("on", logger("guard", "on"), logger("job", "on")),
            feature("off", logger("guard", "off"), logger("job", "off")),
            feature("core", logger("guard", "core"), core=True),
        ]
    )

    def enablement(project: str) -> set[str]:
        reads.append(project)
        if project == "broken":
            raise RuntimeError("no state")
        return {"on"}

    d = Dispatcher(registry, enablement, Observation())
    d.set_mode("guard", Mode.EXECUTE)
    session = d.session()
    session.call("guard", project_id="p", log=log)
    session.call("guard", project_id="p", log=log)
    assert log == ["core", "on", "core", "on"]  # never "off"; "core" is always on
    assert reads == ["p"]  # resolved once per session
    with pytest.raises(HookError, match="could not be read"):
        session.call("guard", project_id="broken", log=log)
    with pytest.raises(HookError, match="called for a project"):
        session.call("guard", log=log)
    d.set_mode("guard", Mode.OBSERVE)  # observing: the same failure is counted, not raised
    assert d.session().call("guard", project_id="broken", log=log).observed
    assert d.observation is not None and d.observation.errors == 1


# ---- failure policy per kind ------------------------------------------------------------------


def test_a_veto_reaches_the_caller_unchanged_and_the_callers_transaction_rolls_back() -> None:
    unit = Unit()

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
            feature("b", logger("guard", "b"), requires=("a",)),
            on={"p": {"a", "b"}},
        )
        unit.conn.execute("BEGIN")
        unit.conn.execute("INSERT INTO t VALUES ('written before the guard')")
        with pytest.raises(kind):
            session.call("guard", project_id="p", log=after)
        unit.conn.execute("ROLLBACK")  # the caller's job on any exception
    assert unit.rows() == [] and after == []  # nothing stayed, and `b` after the veto never ran


def test_firstresult_stops_at_the_first_answer_and_a_wrong_result_type_is_refused() -> None:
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

    @hookimpl("first", priority=Priority.TRYFIRST)
    def wrong(log: list[str]) -> int:
        return 3

    log: list[str] = []
    _, _, session = setup(
        feature("a", silent), feature("b", one), feature("c", two), on={"p": {"a", "b", "c"}}
    )
    out = session.call("first", project_id="p", log=log)
    assert (out.values, log) == (("yes",), ["silent", "one"])
    _, _, session = setup(feature("a", wrong), on={"p": {"a"}})
    with pytest.raises(HookError, match="returned a int"):
        session.call("first", project_id="p", log=[])


def test_an_isolated_failure_rolls_back_its_savepoint_and_its_bookkeeping_and_the_next_one_runs() -> (
    None
):
    unit = Unit()

    @hookimpl("note", phase=0)
    def broken(log: list[str]) -> None:
        unit.conn.execute("INSERT INTO t VALUES ('broken')")
        unit.counter += 10
        raise RuntimeError("secret text of a person")

    @hookimpl("note", phase=1)
    def declines(log: list[str]) -> None:
        unit.counter += 100
        raise Refusal("no")

    @hookimpl("note", phase=2)
    def fine(log: list[str]) -> None:
        unit.conn.execute("INSERT INTO t VALUES ('fine')")
        unit.counter += 1

    _, obs, session = setup(feature("a", broken, declines, fine), on={"p": {"a"}}, unit=unit)
    out = session.call("note", project_id="p", log=[])
    assert unit.rows() == ["fine"] and unit.counter == 1  # the failures left nothing behind
    assert [(f.kind, f.error) for f in out.failures] == [
        ("crash", "RuntimeError"),
        ("refusal", "Refusal"),
    ]
    assert out.degraded and out.called == ("a",)
    assert [r.kind for r in obs.failures] == ["crash", "refusal"]
    assert "secret" not in repr(obs.snapshot())  # the class name only, never the text
    _, _, no_unit = setup(feature("a", fine), on={"p": {"a"}})
    with pytest.raises(HookError, match="unit of work"):
        no_unit.call("note", project_id="p", log=[])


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
    obs = Observation()
    d = Dispatcher(registry, lambda project: {"a"}, obs)
    assert d.mode("guard") is Mode.OBSERVE  # the default
    out = d.session().call("guard", project_id="p", log=log)
    d.session().call("guard", project_id="p", log=log)
    d.session().call("job", log=log)  # an installation hook: every feature that registered
    assert log == [] and out == Outcome(observed=True)
    assert obs.snapshot()["calls"] == {("guard", "a", "p"): 2, ("job", "a", None): 1}
    d.set_mode("job", Mode.EXECUTE)
    with pytest.raises(HookError, match="deferred"):
        d.session().call("job", log=log)

    class Broken(Observation):
        def would_call(self, spec: str, feature_id: str, project_id: str | None) -> None:
            raise RuntimeError("disk full")

    d2 = Dispatcher(registry, lambda project: {"a"}, Broken())
    assert d2.session().call("guard", project_id="p", log=log).observed  # no exception
    assert d2.observation is not None and d2.observation.errors == 1
    with pytest.raises(HookError, match="no hook named"):
        d2.set_mode("nope", Mode.EXECUTE)


def test_the_registry_describes_itself_as_plain_data() -> None:
    registry = Registry(SPECS)
    registry.publish([feature("a", logger("guard", "a", priority=Priority.TRYFIRST))])
    data = registry.describe()
    assert json.loads(json.dumps(data)) == data  # plain, and stable for a generated page
    assert [s["name"] for s in data["specs"]] == ["first", "guard", "job", "note", "read"]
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


# ---- the package keeps to itself --------------------------------------------------------------

SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
HOOKS = SRC / "hooks"


def test_the_hooks_package_imports_nothing_of_the_server() -> None:
    """Read from the files, not from a convention: no import of `api`, `domain`, `plugins` or any
    other part of crewhub_loops, no import that leaves the package, no dynamic import."""
    files = sorted(HOOKS.glob("*.py"))
    assert len(files) >= 6
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.level <= 1, (path.name, "leaves the package")
                mod = node.module or ""
                if node.level == 0:
                    assert not mod.startswith("crewhub_loops") or mod.split(".")[:2] == [
                        "crewhub_loops",
                        "hooks",
                    ], (path.name, mod)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    assert not a.name.startswith("crewhub_loops") or a.name.startswith(
                        "crewhub_loops.hooks"
                    ), (path.name, a.name)
            elif isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
                assert name not in {"__import__", "import_module"}, (path.name, name)


# every way to name the package: its dotted path anywhere (an import, a string, a dynamic import),
# `from crewhub_loops import hooks` (also over several lines), and the relative forms
_CALLS_IT = re.compile(
    rb"crewhub_loops\.hooks"
    rb"|from\s+crewhub_loops\s+import\s+(?:\([^)]*\)|[^\n]*)\bhooks\b"
    rb"|from\s+\.+\s*hooks\b"
    rb"|from\s+\.+\s+import\s+(?:\([^)]*\)|[^\n]*)\bhooks\b"
)


def test_nothing_outside_the_hooks_package_calls_it_yet() -> None:
    """A grep over the server, the plugins and the clients (a text scan: parsing every file would
    take longer than this test may). Only files that hold the word at all are searched."""
    root = SRC.parents[3]
    scanned = 0
    for top in (SRC, root / "plugins", root / "clients"):
        for path in top.rglob("*.py"):
            data = path.read_bytes()
            if b"hooks" not in data or HOOKS in path.parents:
                continue
            scanned += 1
            assert _CALLS_IT.search(data) is None, path
    assert scanned >= 1  # the scan did find files that mention the word
