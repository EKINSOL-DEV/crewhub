"""CL-852 (S3): which features are EFFECTIVE in a project, and the reader behind
`PluginContext.enabled_projects` / `enabled_by`. Everything is read through `FeatureStateStore`
(the clean flag, the fallback to the old tables and the compare stay the store's); nothing here
reads `project_plugins` or any of the four old tables.

A feature is effective in a project when it is ON there (the store's decision; a built-in with no
row follows its default, a plugin with no row is off) AND every feature it requires is effective
and at a version its range allows. The walk is `feature_graph.dependency_ranks`, the same one the
plugin loader uses, so the two cannot disagree on the order.

`ReaderContext` is the hook dispatcher's `Context` for a unit of work that only reads (a request, a
job): `enabled` is `effective_ids` on THAT reader, so a call made inside a write transaction (the
reader is the transaction) sees its own uncommitted switch; `isolated` refuses, because a reader
has nothing to roll back. The dispatcher is not bound to enablement at app start."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import NoReturn

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import feature_graph, features
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    BUILT_IN,
    SCHEDULED_TASKS_ID,
    available_versions,
    evaluate,
    feature_id,
)
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.semver import normalise


def _built_in_default(entry_id: str) -> bool:
    """What a built-in is when no row says: the registry default of a project feature; the two
    switches of their own systems are off until set (the catalogue's `default=False`)."""
    if entry_id in (AUTOMATIONS_ID, SCHEDULED_TASKS_ID):
        return False
    for key, feature in features.REGISTRY.items():
        if feature.type == "bool" and feature_id(key) == entry_id:
            return feature.default is True
    return False


def effective_ids(
    reader: Reader,
    store: FeatureStateStore,
    project_id: str,
    plugins: Mapping[str, PluginManifest],
) -> frozenset[str]:
    """The IDs, built-in and plugin, that are effective in the project. `plugins`: the installed
    plugins by ID. A requirement cycle counts as not effective for its members (fail closed)."""
    states = store.read(reader, project_id, set(plugins))
    versions = available_versions({i: normalise(m.version) for i, m in plugins.items()})
    requires: dict[str, Mapping[str, str]] = {i: b.requires for i, b in BUILT_IN.items()}
    requires.update({i: m.requires.features for i, m in plugins.items() if i not in BUILT_IN})
    ranks = feature_graph.dependency_ranks(requires, ())  # a cycle is not refused here, only unmet
    effective: set[str] = set()
    for entry_id in sorted(requires, key=lambda i: (ranks[i], i)):
        state = states.get(entry_id)
        if state is not None:
            on = state.enabled
        else:
            on = entry_id in BUILT_IN and _built_in_default(entry_id)
        if on and all(
            d.satisfied and d.id in effective for d in evaluate(requires[entry_id], versions)
        ):
            effective.add(entry_id)
    return frozenset(effective)


@dataclass(frozen=True)
class EnabledIn:
    project_id: str
    updated_by: str


def enabled_in(
    reader: Reader, store: FeatureStateStore, plugin_id: str, limit: int
) -> list[EnabledIn]:
    """The live projects a plugin is switched ON for, by project ID, at most `limit`, with who
    switched it (the answer `PluginContext.enabled_projects` always gave)."""
    return [EnabledIn(p, s.updated_by) for p, s in store.enabled_in(reader, plugin_id, limit)]


def enabled_by(
    reader: Reader, store: FeatureStateStore, project_id: str, plugin_id: str
) -> str | None:
    """Who switched the plugin on (or last changed it) for the project, enabled or not; None when
    it was never set there."""
    state = store.get(reader, project_id, plugin_id, {plugin_id})
    return None if state is None else state.updated_by


class ReaderContext:
    """`enabled(project_id)` for a unit of work that only reads; see the module docstring."""

    def __init__(
        self,
        reader: Reader,
        store: FeatureStateStore,
        plugins: Callable[[], Mapping[str, PluginManifest]],
    ) -> None:
        self._reader = reader
        self._store = store
        self._plugins = plugins

    def enabled(self, project_id: str) -> frozenset[str]:
        return effective_ids(self._reader, self._store, project_id, self._plugins())

    def isolated(self) -> AbstractContextManager[None]:
        self._cannot()

    @staticmethod
    def _cannot() -> NoReturn:
        raise RuntimeError("a reader has no savepoint to isolate an implementation in")
