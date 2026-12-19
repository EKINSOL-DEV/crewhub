"""CL-852 (S5): events in observation mode. The dispatcher records who WOULD run for an event in its
project, compares with what the hard-wired path did, and never raises into the write. In memory;
six tests."""

import logging
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts import events as contract_events
from crewhub_loops.contracts.events import ADMIN_EVENT_TYPES, EVENT_TYPES, FEED_TYPES
from crewhub_loops.domain import automations
from crewhub_loops.domain import tx as tx_module
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.hook_commands import TxContext
from crewhub_loops.domain.hook_events import PAYLOAD_SCHEMAS, event_declarations
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import AUTOMATIONS_FEATURE, write_tx
from crewhub_loops.hooks import Dispatcher, Mode, Registration, Registry, hookimpl
from crewhub_loops.hooks.dispatch import Context
from crewhub_loops.hooks.events import AFTER_EVENT, EVENT_HOOKS, ON_EVENT, EventDecl
from crewhub_loops.hooks.observe import Observation
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load

PROJECT = "pr_1"
KEY = ("on_event", "automations", PROJECT)


@hookimpl("on_event")
def _noted(event_type: str) -> None: ...


@hookimpl("on_event")
def _noted_too(event_type: str) -> None: ...


@hookimpl("after_event")
def _later(event_type: str) -> None: ...


def dispatcher(*regs: Registration, observation: Observation | None = None) -> Dispatcher:
    registry = Registry(SPECS)
    registry.publish(regs)
    return Dispatcher(
        registry, observation=observation, events=[EventDecl(*d) for d in event_declarations()]
    )


class Unit:
    """A unit of work whose effective features are given by project."""

    def __init__(self, by_project: dict[str, set[str]]) -> None:
        self._by_project = by_project

    def enabled(self, project_id: str) -> frozenset[str]:
        return frozenset(self._by_project[project_id])

    def isolated(self) -> Any:
        raise RuntimeError("observation never isolates")


class Store:
    """A feature store whose answer for automations is settable, and that counts its reads."""

    def __init__(self, on: bool) -> None:
        self.on = on
        self.reads = 0

    def read(self, reader: Any, project_id: str, plugin_ids: Any) -> dict[str, Any]:
        self.reads += 1
        return {AUTOMATIONS_ID: SimpleNamespace(enabled=self.on)}


def _count(db: Any, table: str) -> int:
    row = db.query(f"SELECT COUNT(*) AS n FROM {table}")[0]  # noqa: S608 - a literal at each call
    return int(row["n"])


def switch_automations(db: Any, enabled: bool, version: int) -> None:
    admin = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
    automations.put_settings(
        db, None, principal=admin, slug="alpha", enabled=enabled, version=version
    )


def test_observation_records_the_subscribers_execution_would_call_in_the_events_project() -> None:
    d = dispatcher(
        Registration("aa", (_noted, _noted_too)),  # two implementations of one feature: both
        Registration("bb", (_noted,)),
        Registration("cc", (_later,)),
        Registration("kk", (_noted,), core=True),  # a core one is always on
    )
    unit: Context = Unit({"pr_1": {"aa", "cc"}, "pr_2": {"bb"}})
    for project in ("pr_1", "pr_2", None):  # no project: nothing to filter by
        d.observe_event(d.session(unit), "ticket.created", project, {})
    calls = d.observation.snapshot()["calls"]
    assert calls == {
        ("on_event", "aa", "pr_1"): 2,
        ("after_event", "cc", "pr_1"): 1,
        ("on_event", "kk", "pr_1"): 1,
        ("on_event", "bb", "pr_2"): 1,
        ("on_event", "kk", "pr_2"): 1,
    }
    d.observe_event(d.session(unit), "not.declared", "pr_1", {})  # counted, not raised
    d.observe_event(d.session(unit), "ticket.created", "pr_9", {})  # a unit that cannot say
    seen = d.observation.snapshot()
    assert seen["undeclared"] == {"not.declared": 1} and seen["errors"] == 1
    assert {s.name: d.mode(s.name) for s in EVENT_HOOKS} == {
        "on_event": Mode.OBSERVE,
        "after_event": Mode.OBSERVE,
    }  # nothing is executed: the mode is observe
    assert d.has_event_subscribers and not dispatcher(Registration("aa")).has_event_subscribers


def test_a_mismatch_with_the_old_switch_is_counted_logged_once_never_raised_one_session_per_tx(
    project_db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    called: list[str] = []

    @hookimpl("on_event")
    def spy(event_type: str) -> None:
        called.append(event_type)  # observe mode must NEVER call a subscriber: no double run

    d = dispatcher(Registration(AUTOMATIONS_ID, (spy,)))
    store = Store(on=True)  # the new path says ON everywhere
    hook_load._observe_events(d, project_db, store, Graph({}))  # type: ignore[arg-type]
    caplog.set_level(logging.WARNING)

    def mismatches() -> int:
        found: dict[Any, int] = d.observation.snapshot()["mismatches"]  # type: ignore[assignment]
        return found.get(KEY, 0)

    with write_tx(project_db, None) as tx:  # the old switch is OFF: the two disagree
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="One")
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Two")
    assert store.reads == 1  # one session per transaction: enablement read once, not per event
    assert mismatches() >= 2 and caplog.text.count("mismatch for automations") == 1
    store.on = False  # both off: the old path made a candidate and the switch is off: agree
    before = mismatches()
    with write_tx(project_db, None) as tx:
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Three")
    assert mismatches() == before
    switch_automations(project_db, True, 0)  # the old switch ON, the new path off: disagree
    with write_tx(project_db, None) as tx:
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Four")
    assert mismatches() > before
    before = mismatches()
    store.on = True  # both on: agree
    with write_tx(project_db, None) as tx:
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Five")
    assert mismatches() == before
    assert _count(project_db, "tickets") == 5  # writes went on
    assert called == []  # the subscriber was observed (counted), never called


def test_a_load_installs_the_observer_for_the_core_and_a_later_load_with_none_clears_it(
    project_db: Any,
) -> None:
    services: dict[str, object] = {}
    hook_load.load(
        manifests=[],
        sdk1_contexts={},
        sdk2=[],
        load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
        services=services,
        db=project_db,
        states=FeatureStateStore(),
    )
    assert project_db.event_observer is not None  # the core's automations subscribed: it runs
    nobody = dispatcher(Registration("aa"))
    hook_load._observe_events(nobody, project_db, FeatureStateStore(), Graph({}))
    assert project_db.event_observer is None  # a reload with no subscriber leaves nothing behind
    with write_tx(project_db, None) as tx:
        assert tx.observer is None  # the whole cost of an emit: this attribute test
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")


def test_an_observer_that_fails_never_reaches_the_write(
    project_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(Observation):  # the recorder AND its own error count both raise
        def would_call(self, *args: Any) -> None:
            raise RuntimeError("record")

        def error(self) -> None:
            raise RuntimeError("error")

    tx_module._failure_logged.clear()
    d = dispatcher(Registration(AUTOMATIONS_ID, (_noted,)), observation=Broken())
    hook_load._observe_events(d, project_db, Store(on=True), Graph({}))  # type: ignore[arg-type]
    with write_tx(project_db, None) as tx:
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="One")
        assert tx.observer_errors == 0  # the dispatcher swallowed it
    seen: list[str] = []

    def boom(*args: Any) -> None:
        seen.append("called")
        raise RuntimeError("a wrongly wired observer")

    project_db.event_observer = boom
    with write_tx(project_db, None) as tx:  # the transaction guards its own call
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Two")
        assert tx.observer_errors >= 1
    with write_tx(project_db, None) as tx:  # a second failing transaction: no second log line
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Two b")
    assert len(seen) >= 2 and len(tx_module._failure_logged) == 1  # ONE line per process
    assert _count(project_db, "tickets") == 3

    def broken_log(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the log call itself fails")

    monkeypatch.setattr(tx_module.logger, "warning", broken_log)  # the fallback is guarded too
    tx_module._failure_logged.clear()
    with write_tx(project_db, None) as tx:
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Three")
    assert _count(project_db, "tickets") == 4


def test_an_isolated_subscriber_that_fails_restores_max_seq_and_the_candidates_and_the_lock_rule(
    project_db: Any,
) -> None:
    def emitting(tx: Any, fail: bool) -> Callable[..., None]:
        @hookimpl("on_event")
        def impl(event_type: str) -> None:
            tx.emit(
                "ticket.moved",
                actor_id="ada",
                project_id=PROJECT,
                payload={"from": "todo", "to": "doing"},
            )
            if fail:
                raise RuntimeError("a feature's own bug")

        return impl

    with write_tx(project_db, None) as tx:
        d = dispatcher(
            Registration("aa", (emitting(tx, False),)), Registration("zz", (emitting(tx, True),))
        )
        d.set_mode("on_event", Mode.EXECUTE)
        count = _count(tx, "events")
        candidates = len(tx.automation_candidates)
        ctx = TxContext(tx, lambda _p: frozenset({"aa", "zz"}), lambda: None)
        outcome = d.session(ctx).call(
            "on_event", project_id=PROJECT, event_type="x", ticket_id=None
        )
        assert [f.feature_id for f in outcome.failures] == ["zz"]  # the failure is recorded...
        assert outcome.called == ("aa",)  # ...and the one before it kept its work
        # only aa's event and candidate are left: zz's emit was rolled back with its savepoint
        assert len(tx.automation_candidates) == candidates + 1
        assert _count(tx, "events") == count + 1
        last = tx.query("SELECT MAX(seq) AS m FROM events")[0]["m"]
        assert tx.max_seq == last  # and `max_seq` is the last event that is really there
    # a transaction holding the database lock never waits for a project's check lock (a thread
    # that holds it may be waiting for the database): an unknown project is read, unpublished
    store = FeatureStateStore()
    lock = store._project_lock(PROJECT)
    done: list[Any] = []

    def read_in_own_transaction() -> None:
        try:
            with write_tx(project_db, None) as tx:
                done.append(store.read(tx, PROJECT, frozenset()))
        except BaseException as exc:  # noqa: BLE001 - the test reports it below
            done.append(exc)

    lock.acquire()
    try:
        worker = threading.Thread(target=read_in_own_transaction)
        worker.start()
        worker.join(2)
        finished = not worker.is_alive()
    finally:
        lock.release()
    worker.join(2)
    assert finished and len(done) == 1 and not isinstance(done[0], BaseException)
    assert store.unclean() == [] and store._clean == {}  # nothing was published from the Tx


def test_a_read_window_never_waits_for_a_project_check_lock(project_db: Any) -> None:
    store = FeatureStateStore()
    lock = store._project_lock(PROJECT)
    done: list[Any] = []

    def read_in_a_window() -> None:
        try:
            with project_db.reading() as window:
                done.append(store.read(window, PROJECT, frozenset()))
        except BaseException as exc:  # noqa: BLE001 - the test reports it below
            done.append(exc)

    lock.acquire()
    try:
        worker = threading.Thread(target=read_in_a_window)
        worker.start()
        worker.join(2)
        finished = not worker.is_alive()
    finally:
        lock.release()
    worker.join(2)
    assert finished and len(done) == 1 and not isinstance(done[0], BaseException)
    assert store.unclean() == [] and store._clean == {}  # nothing was published from the window


def test_the_event_declarations_equal_the_closed_lists_and_the_hooks_are_declared() -> None:
    declared = event_declarations()
    assert [t for t, *_ in declared] == list(EVENT_TYPES)
    assert {t for t, admin, _, _ in declared if admin} == set(ADMIN_EVENT_TYPES)
    assert {t for t, _, feed, _ in declared if feed} == set(FEED_TYPES)
    assert len({t for t, *_ in declared}) == len(declared)  # one declaration per type
    for event_type, schema in PAYLOAD_SCHEMAS.items():  # a schema name is a real model
        assert event_type in EVENT_TYPES and hasattr(contract_events, schema)
    assert {t: s for t, _, _, s in declared if s} == PAYLOAD_SCHEMAS
    assert AUTOMATIONS_FEATURE == AUTOMATIONS_ID  # tx.py cannot import it: held equal here
    assert (ON_EVENT.name, ON_EVENT.kind.value) == ("on_event", "isolate")
    assert (AFTER_EVENT.name, AFTER_EVENT.kind.value) == ("after_event", "deferred")
    assert {s.name for s in SPECS} >= {"on_event", "after_event"}
