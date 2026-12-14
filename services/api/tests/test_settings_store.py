"""CL-689: the compare-and-swap write of a project feature (`settings_store.cas_write`), its 409 body (step A); and a project `enum`
feature read back as its option (step B).

The project feature is the one write with a refusal of its own between the compare and the write (milestones still in use): a stale
revision is answered FIRST, with the status, the code, the sentence and `currentRevision`; only a write on the right revision meets the
milestones refusal. In memory; the work in use is stubbed (it is not this test's subject)."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features


def test_a_stale_revision_is_the_409_body_and_comes_before_the_milestones_refusal(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def switch(on: bool, revision: int) -> None:
        features.set_feature(
            project_db, None, "alpha", "milestones", on, revision=revision, actor_id="ada"
        )

    switch(True, 0)
    monkeypatch.setattr(
        features, "milestones_in_use", lambda _r, _p: {"heldTickets": 1, "unsentHandoffs": 0}
    )
    with pytest.raises(ApiError) as stale:
        switch(False, 0)
    assert (stale.value.status, stale.value.code, stale.value.message, stale.value.detail) == (
        409,
        "version_conflict",
        "The feature was changed by someone else",
        {"currentRevision": 1},
    )
    with pytest.raises(ApiError) as in_use:
        switch(False, 1)
    assert (in_use.value.status, in_use.value.code) == (409, "feature_in_use")
    assert features.feature_value(project_db, "pr_1", "milestones") is True, "neither refusal wrote"


def test_a_project_enum_feature_is_read_back_as_its_option(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-689 (step B): the project registry holds no `enum` today, but the check accepts one; the reader read it back as `True`. An
    invented `enum` feature, written and read as its option; a stored value that is not an option reads as the default."""
    mode = features.Feature("review_mode", "enum", "quick", "Review mode", ("quick", "deep"))
    monkeypatch.setitem(features.REGISTRY, "review_mode", mode)
    states = features.set_feature(
        project_db, None, "alpha", "review_mode", "deep", revision=0, actor_id="ada"
    )
    assert [s.value for s in states if s.feature.key == "review_mode"] == ["deep"]
    assert features.feature_value(project_db, "pr_1", "review_mode") == "deep"
    with project_db.write() as conn:
        conn.execute("UPDATE project_features SET value = '\"gone\"' WHERE key = 'review_mode'")
    assert features.feature_value(project_db, "pr_1", "review_mode") == "quick"
