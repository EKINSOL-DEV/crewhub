"""CL-852 (S3): which features are EFFECTIVE in a project, and the reader behind
`Sdk2Context.enabled_projects` / `enabled_by`. Everything is read through `FeatureStateStore`
(the clean flag, the fallback to the old tables and the compare stay the store's); nothing here
reads `project_plugins` or any of the four old tables.

A feature is effective in a project when it is ON there (the store's decision; a built-in with no
row follows its default, a plugin with no row is off) AND every feature it requires is effective
and at a version its range allows. The walk is `feature_graph.dependency_ranks`, the same one the
plugin loader uses, so the two cannot disagree on the order. This is meant: hooks follow the
EFFECTIVE state (the switch and what it requires), routes and `enabled_projects` follow the
switch alone, as they always did.

`ReaderContext` is the hook dispatcher's `Context` for a unit of work that only reads (a request, a
job): `enabled` is `effective_ids` on THAT reader, so a call made inside a write transaction (the
reader is the transaction) sees its own uncommitted switch; `isolated` refuses, because a reader
has nothing to roll back. The dispatcher is not bound to enablement at app start."""

from collections.abc import Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from types import MappingProxyType
from typing import NoReturn

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import feature_graph
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    BUILT_IN,
    available_versions,
    default_of,
    evaluate,
)
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.plugins.bundled import BUNDLED_BUILT_INS
from crewhub_loops.semver import normalise


class Graph:
    """The dependency graph of the installed features, built ONCE (at load), not per read: the
    requirements, the versions on offer and the order to walk them
    (`feature_graph.dependency_ranks`, the loader's own walker). `plugins`: the installed plugins
    by ID. A requirement cycle is not refused here, only unmet (fail closed): its members are
    never effective."""

    def __init__(
        self,
        plugins: Mapping[str, PluginManifest],
        refuse_for: Collection[str] = (),
        absent: Collection[str] = (),
    ) -> None:
        """`refuse_for`: the plugin IDs whose requirement cycle stops the start (the loader's
        rule, `FeatureCycleError`); none for enablement, which only fails closed. Every
        requirement is COPIED (a manifest's own list may change after the plugin loaded; the walk
        order was computed once)."""
        # CL-859 R1a: a bundled built-in is the built-in: its switch is the feature's
        self.plugin_ids = frozenset(i for i in plugins if i not in BUNDLED_BUILT_INS)
        # `absent` (CL-859 R1a): the bundled built-ins that are unavailable or removed: they keep
        # their entry and saved switch but are never effective and satisfy no requirement
        self.absent = frozenset(absent)
        self.versions = available_versions(
            {i: normalise(m.version) for i, m in plugins.items()}, self.absent
        )
        requires: dict[str, Mapping[str, str]] = {
            i: MappingProxyType(dict(b.requires))
            for i, b in BUILT_IN.items()
            if i not in self.absent
        }
        requires.update(
            {
                i: MappingProxyType(dict(m.requires.features))
                for i, m in plugins.items()
                if i not in BUILT_IN
            }
        )
        # ONE ranking of the plugins and the built-ins together, for the loader (hook order) and
        # for enablement (the walk order)
        self.ranks: Mapping[str, int] = MappingProxyType(
            feature_graph.dependency_ranks(requires, refuse_for)
        )
        self.order = tuple(sorted(requires, key=lambda i: (self.ranks[i], i)))
        self.requires: Mapping[str, Mapping[str, str]] = MappingProxyType(requires)


def effective_ids(
    reader: Reader,
    store: FeatureStateStore,
    project_id: str,
    graph: Graph,
    *,
    original: bool = False,
) -> frozenset[str]:
    """The IDs, built-in and plugin, that are effective in the project: ON (the store's decision;
    `default_of` when there is no row) and every requirement effective at a version its range
    allows. The graph is the caller's, built once.

    RAW OR EFFECTIVE (CL-852, decided here): the plugin route guard and `enabled_projects` read the
    RAW switch (`FeatureStateStore.plugin_switch`: the old row, as ever), because for users nothing
    may change until authority moves to the store; the hook dispatcher reads the EFFECTIVE state
    (this function), because a hook of a feature whose requirement is off must not run. Today the
    two cannot differ: no installed plugin requires another feature. Whoever lets a plugin require
    one (step 13) decides then whether a route also refuses when a requirement is off."""
    # A permission decision must recheck the full dependency chain on the writer's
    # snapshot. An earlier comparison cannot certify the current mirror.
    read = store.read_original if original else store.read
    states = read(reader, project_id, graph.plugin_ids)
    effective: set[str] = set()
    for entry_id in graph.order:
        state = states.get(entry_id)
        on = state.enabled if state is not None else default_of(entry_id)
        if (
            entry_id not in graph.absent
            and on
            and all(
                d.satisfied and d.id in effective
                for d in evaluate(graph.requires[entry_id], graph.versions)
            )
        ):
            effective.add(entry_id)
    return frozenset(effective)


@dataclass(frozen=True)
class EnabledIn:
    project_id: str
    updated_by: str


def enabled_in(
    reader: Reader,
    store: FeatureStateStore,
    plugin_id: str,
    limit: int,
    *,
    excluded: frozenset[str] = frozenset(),
) -> list[EnabledIn]:
    """The live projects a plugin is switched ON for, by project ID, at most `limit`, with who
    switched it (the answer `Sdk2Context.enabled_projects` always gave). CL-859 R1a: a bundled
    built-in is the built-in feature, so its switch is the feature's (`read`), never a
    `project_plugins` row."""
    if plugin_id in BUNDLED_BUILT_INS:
        out: list[EnabledIn] = []
        if limit == 0:
            return out
        for row in reader.query("SELECT id FROM projects WHERE archived_at IS NULL ORDER BY id"):
            state = store.get(reader, str(row["id"]), plugin_id)
            on = state.enabled if state is not None else default_of(plugin_id)
            if on and row["id"] not in excluded:
                out.append(EnabledIn(str(row["id"]), state.updated_by if state else ""))
                if len(out) == limit:
                    break
        return out
    return [
        EnabledIn(p, s.updated_by)
        for p, s in store.enabled_in(reader, plugin_id, limit, excluded=excluded)
    ]


def enabled_by(
    reader: Reader, store: FeatureStateStore, project_id: str, plugin_id: str
) -> str | None:
    """Who switched the plugin on (or last changed it) for the project, enabled or not; None when
    it was never set there. A bundled built-in reads the feature's own switch (CL-859 R1a)."""
    if plugin_id in BUNDLED_BUILT_INS:
        return (lambda s: None if s is None else s.updated_by)(
            store.get(reader, project_id, plugin_id)
        )
    state = store.plugin_switch(reader, project_id, plugin_id)
    return None if state is None else state.updated_by


class ReaderContext:
    """`enabled(project_id)` for a unit of work that only reads; see the module docstring."""

    def __init__(
        self,
        reader: Reader,
        store: FeatureStateStore,
        graph: Graph,
    ) -> None:
        self._reader = reader
        self._store = store
        self._graph = graph

    def enabled(self, project_id: str) -> frozenset[str]:
        return effective_ids(self._reader, self._store, project_id, self._graph)

    def isolated(self) -> AbstractContextManager[None]:
        self._cannot()

    @staticmethod
    def _cannot() -> NoReturn:
        raise RuntimeError("a reader has no savepoint to isolate an implementation in")


class KnownContext:
    """What was enabled in one project at one moment, for a question that is asked later. It has no
    reader."""

    def __init__(self, project_id: str, enabled: Collection[str]) -> None:
        self._project_id = project_id
        self._enabled = frozenset(enabled)

    def enabled(self, project_id: str) -> frozenset[str]:
        if project_id != self._project_id:
            raise ValueError("another project than the one that was read")
        return self._enabled

    def isolated(self) -> AbstractContextManager[None]:
        ReaderContext._cannot()
