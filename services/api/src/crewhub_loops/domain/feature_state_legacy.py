"""CL-851 (6c): the legacy reader. The ONLY Python reader of the four old sources for a project's
feature STATE (value, revision, actor, time); every other reader of that state in this layer goes
through `feature_states.FeatureStateStore`. It is the old side of the compare and the fallback
of a project the store cannot vouch for.

One reader per source:
- the five on/off project features: `features.list_features` (type `bool`);
- automations: `automations.settings`; scheduled tasks: `scheduled_tasks.settings`;
- plugins: `plugins.switch_row`, the row `state_of` and `plugin_enabled` read, for every plugin ID
  that has a row in `project_plugins` (the one query here: the plugin service has no lister, and a
  plugin that is no longer installed still keeps its row).

A row is PRESENT when the stored row exists (its `updated_by` is not None: a never-set feature
reads as the default with no actor), whatever its revision. A plugin row whose ID is one the
catalogue uses for something else (`reserved_ids()`, the loader's own set) is returned in the
second list and never merged into that entry.

WHEN THIS MODULE GOES: with `feature_state_compare.py`, see the docstring there."""

from crewhub_loops.domain import automations, features, scheduled_tasks
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import (
    AUTOMATIONS_ID,
    SCHEDULED_TASKS_ID,
    feature_id,
    reserved_ids,
)
from crewhub_loops.domain.feature_state_store import FeatureStateRow


def read_legacy(reader: Reader, project_id: str) -> tuple[dict[str, FeatureStateRow], list[str]]:
    """The legacy side by feature ID, and the plugin IDs that are built-in IDs."""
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
