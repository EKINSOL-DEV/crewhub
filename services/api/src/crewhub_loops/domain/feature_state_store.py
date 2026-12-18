"""CL-851 (6a): the feature state store, read side. One row per (project, feature ID) in
`project_feature_state` (migration 113): the on/off choice of a project for a feature, with its
revision, actor and time. Nothing reads it yet; the old tables stay the truth. A feature without
a row has never been set."""

from dataclasses import dataclass

from crewhub_loops.domain.common import Reader


@dataclass(frozen=True)
class FeatureStateRow:
    enabled: bool
    revision: int
    updated_by: str | None
    updated_at: str | None


def read(reader: Reader, project_id: str) -> dict[str, FeatureStateRow]:
    """The project's rows by feature ID; a feature never set is absent."""
    return {
        str(r["feature_id"]): FeatureStateRow(
            bool(r["enabled"]), int(r["revision"]), r["updated_by"], r["updated_at"]
        )
        for r in reader.query(
            "SELECT feature_id, enabled, revision, updated_by, updated_at"
            " FROM project_feature_state WHERE project_id = ?",
            (project_id,),
        )
    }
