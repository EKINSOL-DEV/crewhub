"""CL-852 (S3): which features are effective in a project, read through the feature state store;
`enabled_projects` and `enabled_by` answer exactly what the old SQL on `project_plugins` answered;
the plugin route guard reads the same store. In memory; five tests."""

from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import feature_enablement, features
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher, Mode, Registration, Registry
from crewhub_loops.hooks.errors import HookError
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import loader
from crewhub_loops.plugins.click import Click
from crewhub_loops.plugins.loader import _enforced, _switched_on
from plugin_switch_world import switch_app


def manifest(plugin_id: str, **requires: Any) -> PluginManifest:
    return PluginManifest.model_validate(
        {"id": plugin_id, "version": "0.1.0", "title": plugin_id, "sdk": 2, "requires": requires}
    )


def add_project(db: Any, n: int, archived: bool = False) -> str:
    project_id = f"pr_{n}"
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at,"
            " archived_at) VALUES (?, ?, ?, ?, 'leader', 'x', 'x', ?)",
            (project_id, f"p{n}", f"P{n}", f"P{n}", "x" if archived else None),
        )
    return project_id


def switch_plugin(db: Any, project_id: str, plugin_id: str, enabled: bool, by: str = "ada") -> None:
    """A row of the old table; the triggers copy it into the store's table."""
    with db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO project_plugins (project_id, plugin_id, enabled, revision,"
            " updated_at, updated_by) VALUES (?, ?, ?, 1, 'x', ?)",
            (project_id, plugin_id, int(enabled), by),
        )


def drift(db: Any, project_id: str, plugin_id: str) -> None:
    """The table says the opposite of the old tables (a writer the triggers missed)."""
    with db.write() as w:
        w.execute(
            "UPDATE project_feature_state SET enabled = 1 - enabled, updated_by = CASE updated_by WHEN 'ada' THEN 'leader' ELSE 'ada' END WHERE project_id = ?"
            " AND feature_id = ?",
            (project_id, plugin_id),
        )


def old_enabled_projects(db: Any, plugin_id: str, limit: Any) -> list[tuple[str, str]]:
    """The query `Sdk2Context.enabled_projects` ran before the store read it."""
    rows = db.query(
        "SELECT p.id, pp.updated_by FROM project_plugins pp JOIN projects p ON p.id = pp.project_id"
        " WHERE pp.plugin_id = ? AND pp.enabled = 1 AND p.archived_at IS NULL"
        " ORDER BY p.id LIMIT ?",
        (plugin_id, limit),
    )
    return [(r["id"], r["updated_by"]) for r in rows]


def test_a_feature_is_effective_when_it_is_on_and_everything_it_requires_is(
    project_db: Any,
) -> None:
    plugins = {
        "base": manifest("base"),
        "needy": manifest("needy", features={"base": ">=0.1.0", "releases": ">=1.0.0 <2.0.0"}),
        "newer": manifest("newer", features={"base": ">=2.0.0"}),  # a range base does not meet
    }
    graph = feature_enablement.Graph(plugins)  # built once
    store = FeatureStateStore()

    def effective() -> list[str]:
        return sorted(feature_enablement.effective_ids(project_db, store, "pr_1", graph))

    for plugin_id in plugins:
        switch_plugin(project_db, "pr_1", plugin_id, True)
    assert effective() == ["base"]  # needy: releases is off; newer: its range is not met
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    assert effective() == ["base", "needy", "releases"]
    switch_plugin(
        project_db, "pr_1", "base", False
    )  # the dependency goes off: so does what needs it
    assert effective() == ["releases"]
    switch_plugin(project_db, "pr_1", "base", True)
    # the table has drifted from the old tables: the old tables answer, the project is not clean
    drift(project_db, "pr_1", "needy")
    drifted = FeatureStateStore()
    assert sorted(feature_enablement.effective_ids(project_db, drifted, "pr_1", graph)) == [
        "base",
        "needy",
        "releases",
    ]
    assert drifted.unclean() == ["pr_1"]
    # a call made inside the write transaction sees its OWN uncommitted switch
    with write_tx(project_db, None) as tx:
        tx.execute(
            "UPDATE project_plugins SET enabled = 0 WHERE project_id = 'pr_1' AND plugin_id = 'base'"
        )
        inside = feature_enablement.effective_ids(tx, FeatureStateStore(), "pr_1", graph)
    assert sorted(inside) == ["releases"]
    # the graph is a SNAPSHOT: a manifest's list changed after the load changes nothing in it
    plugins["base"].requires.features["needy"] = ">=0.1.0"
    assert dict(graph.requires["base"]) == {} and graph.ranks["needy"] > graph.ranks["base"]


def test_enabled_projects_returns_what_the_old_query_returned(project_db: Any) -> None:
    for n in (2, 4):
        add_project(project_db, n)
    add_project(project_db, 3, archived=True)
    for pid, on, by in (
        ("pr_1", True, "ada"),
        ("pr_2", True, "leader"),
        ("pr_3", True, "ada"),
        ("pr_4", False, "ada"),
    ):
        switch_plugin(project_db, pid, "hello", on, by)
    switch_plugin(project_db, "pr_1", "other", True)  # another plugin's row is not this plugin's

    def new(store: FeatureStateStore, limit: Any) -> list[tuple[str, str]]:
        found = feature_enablement.enabled_in(project_db, store, "hello", limit)
        return [(r.project_id, r.updated_by) for r in found]

    store = FeatureStateStore()
    for limit in (-1, 0, 1, 2, 10, "1", " 2", "-1", True, 1.0):  # as SQLite bound them
        assert new(store, limit) == old_enabled_projects(project_db, "hello", limit)
    for refused in ("x", 1.5, None):  # the old query raised for these; so does the new one
        with pytest.raises(ValueError):
            new(store, refused)
    assert new(store, 10) == [("pr_1", "ada"), ("pr_2", "leader")]
    assert new(store, -1) == [("pr_1", "ada"), ("pr_2", "leader")]
    drift(project_db, "pr_2", "hello")  # the mirror drifts AFTER the store knew it clean
    assert new(store, 10) == old_enabled_projects(project_db, "hello", 10)  # the old rows answer
    assert store.unclean() == ["pr_2"]
    with project_db.write() as w:
        w.execute(  # repaired while the store still holds it as not clean
            "UPDATE project_feature_state SET enabled = 1 - enabled,"
            " updated_by = CASE updated_by WHEN 'ada' THEN 'leader' ELSE 'ada' END WHERE project_id = 'pr_2' AND feature_id = 'hello'"
        )
    assert new(store, 10) == old_enabled_projects(project_db, "hello", 10)


def test_enabled_by_returns_what_the_old_query_returned(project_db: Any) -> None:
    add_project(project_db, 2)
    add_project(project_db, 3)
    switch_plugin(project_db, "pr_1", "hello", True, "leader")
    switch_plugin(project_db, "pr_2", "hello", False)  # a row that is off still names who

    def old(project_id: str) -> str | None:
        row = project_db.query_one(
            "SELECT updated_by FROM project_plugins WHERE project_id = ? AND plugin_id = 'hello'",
            (project_id,),
        )
        return None if row is None else str(row["updated_by"])

    store = FeatureStateStore()
    for pid in ("pr_1", "pr_2", "pr_3"):  # on, off, never set
        assert feature_enablement.enabled_by(project_db, store, pid, "hello") == old(pid)
    assert (old("pr_1"), old("pr_2"), old("pr_3")) == ("leader", "ada", None)
    odds: list[Any] = [None, 5, b"pr_1"]
    for odd in odds:  # the old `project_id = ?` found no row: never a wildcard
        assert feature_enablement.enabled_by(project_db, store, odd, "hello") is None
    drift(project_db, "pr_1", "hello")  # after the store knew it clean: the old row still names
    assert feature_enablement.enabled_by(project_db, store, "pr_1", "hello") == "leader"


def test_the_route_guard_reads_the_store_and_an_unreadable_state_is_off(
    project_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route and boolean probe agree on the project's switch, even on a failed read."""
    state = switch_app(project_db)

    def on() -> bool:
        return _switched_on(state, "pr_1", "hello")

    assert not on()  # never switched
    switch_plugin(project_db, "pr_1", "hello", True)
    assert on()
    switch_plugin(project_db, "pr_1", "hello", False)
    assert not on()  # a row that is off
    guard: Any = _enforced("hello", "Hello").dependency
    request = SimpleNamespace(
        path_params={"slug": "alpha"}, app=SimpleNamespace(state=SimpleNamespace(chl=state))
    )
    with pytest.raises(ApiError) as off:
        guard(request, None, Click())
    assert (off.value.code, off.value.status) == ("plugin_off", 409)
    assert "switches it on in Settings" in off.value.message
    switch_plugin(project_db, "pr_1", "hello", True)
    state.feature_states.verify(project_db, "pr_1")  # clean: the store has trusted the mirror
    assert state.feature_states.unclean() == []
    drift(project_db, "pr_1", "hello")  # the mirror says off AFTER the check; same store
    assert on()  # the old row still answers: on
    assert state.feature_states.unclean() == ["pr_1"]
    switch_plugin(project_db, "pr_1", "hello", False)
    state.feature_states.verify(project_db, "pr_1")
    with project_db.write() as w:
        w.execute(  # OFF in the old table, the mirror turned ON by a stray writer
            "UPDATE project_feature_state SET enabled = 1 WHERE project_id = 'pr_1'"
            " AND feature_id = 'hello'"
        )
    assert not on()  # never opens a route the old switch keeps shut

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(state.feature_states, "plugin_switch", broken)
    assert not on()  # an unreadable state is off: the route says 409 `plugin_off`

    # the dependency itself: a project that is not there keeps its 404; a read that fails is 409
    with pytest.raises(ApiError) as switch_unreadable:
        guard(request, None, Click())
    assert switch_unreadable.value.message == off.value.message
    request.path_params["slug"] = "nope"
    with pytest.raises(ApiError) as missing:
        guard(request, None, Click())
    assert missing.value.code == "not_found"
    monkeypatch.setattr(loader, "get_project", broken)
    with pytest.raises(ApiError) as unreadable:
        guard(request, None, Click())
    assert (unreadable.value.code, unreadable.value.status) == ("plugin_off", 409)
    assert unreadable.value.message == off.value.message


def test_the_dispatcher_takes_enablement_from_the_callers_reader_and_a_reader_cannot_isolate(
    project_db: Any,
) -> None:
    plugins = {"aaa": manifest("aaa"), "bbb": manifest("bbb")}
    spec = SPECS[0]  # on_state_changed, an isolated hook
    registry = Registry(SPECS)

    from crewhub_loops.hooks import hookimpl

    @hookimpl(spec.name)
    def noted(feature_id: str, enabled: bool) -> None:  # pragma: no cover - observe calls nothing
        raise AssertionError("observe mode calls nobody")

    registry.publish([Registration("aaa", (noted,)), Registration("bbb", (noted,))])
    switch_plugin(project_db, "pr_1", "aaa", True)
    dispatcher = Dispatcher(registry)  # no enablement bound at start: the call brings it
    store = FeatureStateStore()
    context = feature_enablement.ReaderContext(project_db, store, feature_enablement.Graph(plugins))
    assert (
        dispatcher.session(context)
        .call(spec.name, project_id="pr_1", feature_id="x", enabled=True)
        .observed
    )
    assert dispatcher.observation.snapshot()["calls"] == {(spec.name, "aaa", "pr_1"): 1}
    dispatcher.set_mode(spec.name, Mode.EXECUTE)
    with pytest.raises(HookError, match="could not isolate"):  # a reader has no savepoint
        dispatcher.session(context).call(spec.name, project_id="pr_1", feature_id="x", enabled=True)
