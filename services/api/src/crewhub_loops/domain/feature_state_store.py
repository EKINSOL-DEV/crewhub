"""CL-851 (6a, 6b, 6c): the TABLE adapter of `feature_states.FeatureStateStore`: one row per
(project, feature ID) in `project_feature_state` (migration 113), the on/off choice of a project for
a feature, with its revision, actor and time. Triggers (113) copy every write of the four old
sources into it. A feature without a row has never been set. A caller reads feature state ONLY
through `FeatureStateStore` (`read_table` is its table side, and the compare's); reading the table
here would answer without the clean flag that says whether the table can be trusted.

THE MEANING OF "ON" is defined once, in the SQL view `legacy_feature_state` (migration 113): the
truthiness of the catalogue's own reader (`features._state`, `bool(json.loads(value))`), stored as
0 or 1. This reader is strict about it: a stored `enabled` that is not exactly 0 or 1 (or a
revision that is not a whole number) is returned as `enabled=None`, which can never equal what an
old reader says, so the compare reports it instead of coercing it.

THE BACKFILL CANNOT COLLIDE: the view leaves out plugin rows with a built-in ID, so the seven
built-in IDs and the plugin rows never share an ID. (The comment in migration 113, "a collision of
two sources on one ID fails on the primary key", is out of date. An applied migration is not
edited for a comment: it is fixed when a later migration creates the view again.)"""

from dataclasses import dataclass

from crewhub_loops.domain.common import Reader

# the twelve triggers of migration 113: an insert, an update and a move (change of identity) trigger
# on each of the four old tables. A rebuild of an old table drops its triggers (SQLite drops them
# with the table), so the rebuilding migration must create them again; `missing_triggers` is how a
# test sees that.
EXPECTED_TRIGGERS = frozenset(
    f"project_feature_state_{source}_{event}"
    for source in ("features", "plugins", "automations", "scheduled")
    for event in ("ins", "upd", "move")
)


@dataclass(frozen=True)
class FeatureStateRow:
    enabled: bool | None  # None: the stored value is not exactly 0 or 1
    revision: int
    updated_by: str
    updated_at: str


def read_table(reader: Reader, project_id: str) -> dict[str, FeatureStateRow]:
    """The project's rows by feature ID; a feature never set is absent."""
    out: dict[str, FeatureStateRow] = {}
    for r in reader.query(
        "SELECT feature_id, enabled, revision, updated_by, updated_at, typeof(enabled) AS et,"
        " typeof(revision) AS rt FROM project_feature_state WHERE project_id = ?",
        (project_id,),
    ):
        canonical = r["et"] == "integer" and r["enabled"] in (0, 1) and r["rt"] == "integer"
        out[str(r["feature_id"])] = FeatureStateRow(
            bool(r["enabled"]) if canonical else None,
            int(r["revision"]) if r["rt"] == "integer" else -1,
            str(r["updated_by"]),
            str(r["updated_at"]),
        )
    return out


def read_feature_rows(reader: Reader, feature_id: str) -> dict[str, FeatureStateRow]:
    """One feature's rows by project ID (the table side of `FeatureStateStore.enabled_in`)."""
    out: dict[str, FeatureStateRow] = {}
    for r in reader.query(
        "SELECT project_id, enabled, revision, updated_by, updated_at, typeof(enabled) AS et,"
        " typeof(revision) AS rt FROM project_feature_state WHERE feature_id = ?",
        (feature_id,),
    ):
        canonical = r["et"] == "integer" and r["enabled"] in (0, 1) and r["rt"] == "integer"
        out[str(r["project_id"])] = FeatureStateRow(
            bool(r["enabled"]) if canonical else None,
            int(r["revision"]) if r["rt"] == "integer" else -1,
            str(r["updated_by"]),
            str(r["updated_at"]),
        )
    return out


def missing_triggers(reader: Reader) -> list[str]:
    """The triggers of migration 113 that are not in the database (empty = all twelve are there)."""
    present = {
        str(r["name"])
        for r in reader.query("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    }
    return sorted(EXPECTED_TRIGGERS - present)
