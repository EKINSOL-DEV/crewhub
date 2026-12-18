"""CL-851 (6a): the old reads against the new store, for one project. Read-only; no route calls it
yet (the cutover parts do).

The OLD side is what the catalogue reads today, one reader per source:
- the five on/off project features: `features.list_features` (type `bool`; revision 0 = never set);
- automations: `automations.settings` (`version` 0 = never set);
- scheduled tasks: `scheduled_tasks.settings` (`version` 0 = never set);
- plugins: `plugins.switch_row`, the row `state_of` and `plugin_enabled` read (revision 0 = never
  set), for every plugin ID that has a row in `project_plugins` (the one query here: the plugin
  service has no lister, and a plugin that is no longer installed still keeps its row).

A feature never set is absent on the old side and must be absent on the new side. A row differs
when its value, revision, actor or time differs, or when only one side has it."""

from dataclasses import dataclass

from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    SCHEDULED_TASKS_ID,
    feature_id,
)
from crewhub_loops.domain.feature_state_store import FeatureStateRow, read


@dataclass(frozen=True)
class Comparison:
    feature_id: str
    old: FeatureStateRow | None
    new: FeatureStateRow | None

    @property
    def same(self) -> bool:
        return self.old == self.new


def _old(reader: Reader, project_id: str) -> dict[str, FeatureStateRow]:
    out: dict[str, FeatureStateRow] = {}
    for state in features.list_features(reader, project_id):
        if state.feature.type == "bool" and state.revision > 0:
            out[feature_id(state.feature.key)] = FeatureStateRow(
                state.value is True, state.revision, state.updated_by, state.updated_at
            )
    for entry_id, row in (
        (AUTOMATIONS_ID, automations.settings(reader, project_id)),
        (SCHEDULED_TASKS_ID, scheduled_tasks.settings(reader, project_id)),
    ):
        if row["version"] > 0:
            out[entry_id] = FeatureStateRow(
                row["enabled"], row["version"], row["updatedBy"], row["updatedAt"]
            )
    for r in reader.query(
        "SELECT plugin_id FROM project_plugins WHERE project_id = ?", (project_id,)
    ):
        plugin_id = str(r["plugin_id"])
        stored = plugin_service.switch_row(reader, project_id, plugin_id)
        if stored is not None:
            out[plugin_id] = FeatureStateRow(
                bool(stored["enabled"]),
                int(stored["revision"]),
                stored["updated_by"],
                stored["updated_at"],
            )
    return out


def compare(reader: Reader, project_id: str) -> list[Comparison]:
    """One row per feature ID that either side has, in ID order."""
    old, new = _old(reader, project_id), read(reader, project_id)
    return [Comparison(i, old.get(i), new.get(i)) for i in sorted(old.keys() | new.keys())]
