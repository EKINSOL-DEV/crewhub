"""CL-852 (S5): events in observation mode. The dispatcher records who WOULD run for an event in its
project, compares with what the hard-wired path did, and never raises into the write. In memory;
five tests."""

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.contracts.events import ADMIN_EVENT_TYPES, EVENT_TYPES, FEED_TYPES
from crewhub_loops.domain import automations
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.hook_commands import TxContext
from crewhub_loops.domain.hook_events import event_declarations
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher, Mode, Registration, Registry, hookimpl
from crewhub_loops.hooks.dispatch import Context
from crewhub_loops.hooks.events import AFTER_EVENT, EVENT_HOOKS, ON_EVENT, EventDecl
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load

PROJECT = "pr_1"
ADA = SimpleNamespace(id="ada")


@hookimpl("on_event")
def _noted(event_type: str) -> None: ...


@hookimpl("after_event")
def _later(event_type: str) -> None: ...


def dispatcher(*regs: Registration) -> Dispatcher:
    registry = Registry(SPECS)
    registry.publish(regs)
    return Dispatcher(registry, events=[EventDecl(*d) for d in event_declarations()])


class Unit:
    """A unit of work whose effective features are given by project."""

    def __init__(self, by_project: dict[str, set[str]]) -> None:
        self._by_project = by_project

    def enabled(self, project_id: str) -> frozenset[str]:
        return frozenset(self._by_project[project_id])

    def isolated(self) -> Any:
        raise RuntimeError("observation never isolates")


def test_observation_records_the_features_that_would_run_in_the_events_project() -> None:
    d = dispatcher(
        Registration("aa", (_noted,)), Registration("bb", (_noted,)), Registration("cc", (_later,))
    )
    unit: Context = Unit({"pr_1": {"aa", "cc"}, "pr_2": {"bb"}})
    d.observe_event(unit, "ticket.created", "pr_1", {})
    d.observe_event(unit, "ticket.created", "pr_2", {})
    d.observe_event(unit, "ticket.created", None, {})  # no project: nothing to filter by
    seen = d.observation.snapshot()
    assert seen["calls"] == {
        ("on_event", "aa", "pr_1"): 1,
        ("after_event", "cc", "pr_1"): 1,
        ("on_event", "bb", "pr_2"): 1,
    }
    d.observe_event(unit, "not.declared", "pr_1", {})  # counted, not raised
    d.observe_event(
        unit, "ticket.created", "pr_9", {}
    )  # a unit that cannot say: counted, not raised
    seen = d.observation.snapshot()
    assert seen["undeclared"] == {"not.declared": 1} and seen["errors"] == 1
    assert {s.name: d.mode(s.name) for s in EVENT_HOOKS} == {
        "on_event": Mode.OBSERVE,
        "after_event": Mode.OBSERVE,
    }  # nothing is executed: the mode is observe


def test_a_mismatch_with_the_hardwired_candidates_is_counted_logged_once_and_never_raised(
    project_db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    d = dispatcher(Registration("automations", (_noted,)))
    hook_load._observe_events(d, project_db, FeatureStateStore(), [])
    assert project_db.event_observer is not None
    caplog.set_level(logging.WARNING)
    with write_tx(project_db, None) as tx:  # automations is off here: the old path still made a
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="One")  # candidate
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Two")
    seen = d.observation.snapshot()
    assert seen["mismatches"] == {("on_event", "automations", PROJECT): 2}
    assert caplog.text.count("mismatch for automations") == 1  # once per hook, feature and project
    from crewhub_loops.auth.deps import Principal

    admin = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
    automations.put_settings(
        project_db, None, principal=admin, slug="alpha", enabled=True, version=0
    )
    with write_tx(project_db, None) as tx:  # on now: the two agree
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Three")
    assert d.observation.snapshot()["mismatches"] == {("on_event", "automations", PROJECT): 2}
    assert project_db.query_one("SELECT COUNT(*) AS n FROM tickets")["n"] == 3  # the writes went on


def test_with_no_subscriber_nothing_is_observed_and_an_emit_costs_one_attribute_test(
    project_db: Any, tmp_path: Path
) -> None:
    none = dispatcher(Registration("aa"))
    assert not none.has_event_subscribers
    services: dict[str, object] = {}
    hook_load.load(
        manifests=[],
        sdk1_contexts={},
        sdk2=[],
        load_module=lambda m, f: None,  # type: ignore[arg-type, return-value]
        migrate=lambda m, f: None,
        services=services,
        db=project_db,
        states=FeatureStateStore(),
    )
    assert project_db.event_observer is None  # nothing subscribed: nothing installed
    with write_tx(project_db, None) as tx:
        assert tx.observer is None  # the whole cost of an emit: this test
        create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")
    assert dispatcher(Registration("aa", (_later,))).has_event_subscribers


def test_an_isolated_subscriber_that_fails_restores_max_seq_and_the_candidates_and_the_next_runs(
    project_db: Any,
) -> None:
    ran: list[str] = []

    def emitting(tx: Any, fail: bool) -> Callable[..., None]:
        @hookimpl("on_event")
        def impl(event_type: str) -> None:
            tx.emit(
                "ticket.moved",
                actor_id="ada",
                project_id=PROJECT,
                payload={"from": "todo", "to": "doing"},
            )
            ran.append("emitted")
            if fail:
                raise RuntimeError("a feature's own bug")

        return impl

    with write_tx(project_db, None) as tx:
        d = dispatcher(
            Registration("aa", (emitting(tx, False),)),
            Registration("zz", (emitting(tx, True),)),
        )
        d.set_mode("on_event", Mode.EXECUTE)
        before = (tx.max_seq, len(tx.automation_candidates), project_db_events(tx))
        ctx = TxContext(tx, lambda _p: frozenset({"aa", "zz"}), lambda: None)
        outcome = d.session(ctx).call(
            "on_event", project_id=PROJECT, event_type="x", ticket_id=None
        )
        assert [f.feature_id for f in outcome.failures] == ["zz"]  # the failure is recorded...
        assert outcome.called == ("aa",)  # ...and the one before it kept its work
        # only aa's event and candidate are left: zz's emit was rolled back with its savepoint
        assert len(tx.automation_candidates) == before[1] + 1
        assert project_db_events(tx) == before[2] + 1 and tx.max_seq > before[0]
        last = tx.query("SELECT MAX(seq) AS m FROM events")[0]["m"]
        assert tx.max_seq == last  # and `max_seq` is the last event that is really there
    # a transaction holding the database lock never waits for a project's check lock (a thread
    # that holds it may be waiting for the database): an unknown project is read, unpublished
    store = FeatureStateStore()
    lock = store._project_lock(PROJECT)
    lock.acquire()
    try:
        with write_tx(project_db, None) as tx:
            reader = threading.Thread(target=store.read, args=(tx, PROJECT))
            reader.start()
            reader.join(2)
            assert not reader.is_alive()
    finally:
        lock.release()
    assert store.unclean() == [] and store._clean == {}  # nothing was published from the Tx


def project_db_events(tx: Any) -> int:
    return int(tx.query_one("SELECT COUNT(*) AS n FROM events")["n"])


def test_the_event_declarations_equal_the_closed_lists_and_the_hooks_are_declared() -> None:
    declared = event_declarations()
    assert [t for t, _, _ in declared] == list(EVENT_TYPES)
    assert {t for t, admin, _ in declared if admin} == set(ADMIN_EVENT_TYPES)
    assert {t for t, _, feed in declared if feed} == set(FEED_TYPES)
    assert len({t for t, _, _ in declared}) == len(declared)  # one declaration per type
    assert (ON_EVENT.name, ON_EVENT.kind.value) == ("on_event", "isolate")
    assert (AFTER_EVENT.name, AFTER_EVENT.kind.value) == ("after_event", "deferred")
    assert {s.name for s in SPECS} >= {"on_event", "after_event"}
