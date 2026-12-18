"""CL-851 (6a, 6b): the old reads against the new store, for one project. Read-only; no route calls
it yet (the cutover parts do).

The OLD side is what the catalogue reads today, one reader per source:
- the five on/off project features: `features.list_features` (type `bool`);
- automations: `automations.settings`; scheduled tasks: `scheduled_tasks.settings`;
- plugins: `plugins.switch_row`, the row `state_of` and `plugin_enabled` read, for every plugin ID
  that has a row in `project_plugins` (the one query here: the plugin service has no lister, and a
  plugin that is no longer installed still keeps its row).

A row is PRESENT on the old side when the stored row exists (its `updated_by` is not None: a
never-set feature reads as the default with no actor), whatever its revision. A row differs when
its value, revision, actor or time differs, or when only one side has it. A plugin row whose ID
is one the catalogue uses for something else (`reserved_ids()`, the loader's own set) is reported
as `problem="reserved_plugin_id"` and never merged into that entry: the plugin loader refuses such
a plugin, and migration 113 skips such a row.

WHEN THIS MODULE GOES: with the legacy readers above, when no code writes the four old tables for
feature state any more (after the engines move to the store, steps 14 to 17, and before step 18
retires the adapters), and the compare has been clean for one full release cycle. Until then it is
the only net for drift between two writers of truth."""

from dataclasses import dataclass

from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    SCHEDULED_TASKS_ID,
    feature_id,
    reserved_ids,
)
from crewhub_loops.domain.feature_state_store import FeatureStateRow, read


@dataclass(frozen=True)
class Comparison:
    feature_id: str
    old: FeatureStateRow | None
    new: FeatureStateRow | None
    problem: str | None = None

    @property
    def same(self) -> bool:
        return self.problem is None and self.old == self.new


def _old(reader: Reader, project_id: str) -> tuple[dict[str, FeatureStateRow], list[str]]:
    """The old side by feature ID, and the plugin IDs that are built-in IDs."""
    out: dict[str, FeatureStateRow] = {}
    reserved_found: list[str] = []
    reserved = reserved_ids()
    for state in features.list_features(reader, project_id):
        if state.feature.type == "bool" and state.updated_by is not None:
            out[feature_id(state.feature.key)] = FeatureStateRow(
                state.value is True, state.revision, state.updated_by, str(state.updated_at)
            )
    for entry_id, row in (
        (AUTOMATIONS_ID, automations.settings(reader, project_id)),
        (SCHEDULED_TASKS_ID, scheduled_tasks.settings(reader, project_id)),
    ):
        if row["updatedBy"] is not None:
            out[entry_id] = FeatureStateRow(
                bool(row["enabled"]), row["version"], row["updatedBy"], str(row["updatedAt"])
            )
    for r in reader.query(
        "SELECT plugin_id FROM project_plugins WHERE project_id = ?", (project_id,)
    ):
        plugin_id = str(r["plugin_id"])
        stored = plugin_service.switch_row(reader, project_id, plugin_id)
        if stored is None:
            continue
        if plugin_id in reserved:
            reserved_found.append(plugin_id)
            continue
        out[plugin_id] = FeatureStateRow(
            bool(stored["enabled"]),
            int(stored["revision"]),
            str(stored["updated_by"]),
            str(stored["updated_at"]),
        )
    return out, reserved_found


def compare(reader: Reader, project_id: str) -> list[Comparison]:
    """One row per feature ID that either side has, in ID order."""
    old, reserved = _old(reader, project_id)
    new = read(reader, project_id)
    # an ID that only a reserved plugin row holds is reported once, as the problem it is
    ids = [i for i in old.keys() | new.keys() if i in old or i not in reserved]
    rows = [Comparison(i, old.get(i), new.get(i)) for i in ids]
    rows += [Comparison(i, None, new.get(i), "reserved_plugin_id") for i in reserved]
    return sorted(rows, key=lambda c: (c.feature_id, c.problem or ""))
