"""CL-689 (step C): a person (an admin) who switches a project feature writes ONE audit row in the same transaction, in the shape of the
installation feature's row: the key, the revision, the value, and the value before and after. A write that changes nothing writes one too;
a refused write (a stale revision, milestones still in use) writes none. In memory."""

import json

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features


def test_a_persons_switch_of_a_project_feature_is_audited_like_an_installation_feature(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rows() -> list[tuple[str, str, str, str, dict[str, object], str, str]]:
        return [
            (
                r["actor_id"],
                r["action"],
                r["target_id"],
                r["on_behalf_of"] or "",
                json.loads(r["evidence"]),
                r["transition"],
                r["outcome"],
            )
            for r in project_db.conn.execute(
                "SELECT * FROM audit_entries WHERE action = 'feature.project.set' ORDER BY id"
            )
        ]

    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    features.set_feature(project_db, None, "alpha", "releases", True, revision=1, actor_id="ada")
    with pytest.raises(ApiError) as stale:
        features.set_feature(
            project_db, None, "alpha", "releases", False, revision=1, actor_id="ada"
        )
    assert (stale.value.status, stale.value.code) == (409, "version_conflict")
    assert rows() == [
        (
            "ada",
            "feature.project.set",
            "pr_1",
            "",
            {"key": "releases", "revision": 1, "value": True},
            "false -> true",
            "set",
        ),
        (
            "ada",
            "feature.project.set",
            "pr_1",
            "",
            {"key": "releases", "revision": 2, "value": True},
            "true -> true",
            "set",
        ),
    ], "one row per write, a write that changes nothing included; the stale write wrote none"

    # the refusal between the compare and the write: milestones still in use (stubbed, as in
    # test_settings_store.py) is `feature_in_use` on the right revision, and writes no row
    features.set_feature(project_db, None, "alpha", "milestones", True, revision=0, actor_id="ada")
    monkeypatch.setattr(
        features, "milestones_in_use", lambda _r, _p: {"heldTickets": 1, "unsentHandoffs": 0}
    )
    with pytest.raises(ApiError) as in_use:
        features.set_feature(
            project_db, None, "alpha", "milestones", False, revision=1, actor_id="ada"
        )
    assert (in_use.value.status, in_use.value.code) == (409, "feature_in_use")
    assert [r[4] for r in rows()[2:]] == [{"key": "milestones", "revision": 1, "value": True}], (
        "only the switch on wrote a row; the refused switch off wrote none"
    )
