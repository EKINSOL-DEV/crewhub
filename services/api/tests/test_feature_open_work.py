"""Turning off a feature must leave open work reachable in its own project."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features


def _switch(db: Database, key: str, enabled: bool, revision: int, slug: str = "alpha") -> None:
    features.set_feature(db, None, slug, key, enabled, revision=revision, actor_id="ada")


def _check_protection(db: Database, key: str, code: str) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_2', 'beta', 'BE', 'Beta', 'leader', 't', 't')"
        )
    _switch(db, key, True, 0, "beta")
    _switch(db, key, False, 1, "beta")
    assert features.feature_value(db, "pr_2", key) is False

    before = db.query("SELECT id FROM audit_entries ORDER BY id")
    with pytest.raises(ApiError) as stale:
        _switch(db, key, False, 0)
    assert stale.value.code == "version_conflict"
    with pytest.raises(ApiError) as busy:
        _switch(db, key, False, 1)
    assert (busy.value.status, busy.value.code) == (409, code)
    assert features.feature_value(db, "pr_1", key) is True
    assert db.query("SELECT id FROM audit_entries ORDER BY id") == before


@pytest.mark.parametrize("state", ["requested", "running", "cancelling"])
def test_open_deploy_blocks_switch_off_until_finished(project_db: Database, state: str) -> None:
    db = project_db
    _switch(db, features.DEPLOY, True, 0)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO deploys (id, project_id, state, repo, branch, sha, requested_by,"
            " requested_at, claimed_by) VALUES ('d', 'pr_1', ?, 'org/app', 'main', ?, 'ada', 't', ?)",
            (state, "a" * 40, None if state == "requested" else "leader"),
        )
    _check_protection(db, features.DEPLOY, "deploy_in_flight")
    with db.write() as conn:
        conn.execute("UPDATE deploys SET state = 'cancelled', finished_at = 't' WHERE id = 'd'")
    _switch(db, features.DEPLOY, False, 1)
    assert features.feature_value(db, "pr_1", features.DEPLOY) is False
    assert db.query_one("SELECT id FROM deploys WHERE id = 'd'") is not None


def test_draft_blocks_switch_off_but_published_release_stays_readable(project_db: Database) -> None:
    db = project_db
    _switch(db, features.RELEASES, True, 0)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at)"
            " VALUES ('t', 'AL-1', 'pr_1', 1, 'Release', 'task', 'planned', 'ada', 't', 't', 't')"
        )
        conn.execute(
            "INSERT INTO releases (id, project_id, number, title, state, ticket_id,"
            " requested_lead_id, created_by, created_at, updated_at)"
            " VALUES ('r', 'pr_1', 1, 'Release', 'draft', 't', 'leader', 'ada', 't', 't')"
        )
    _check_protection(db, features.RELEASES, "draft_exists")
    with db.write() as conn:
        conn.execute("UPDATE releases SET state = 'published', published_at = 't' WHERE id = 'r'")
    _switch(db, features.RELEASES, False, 1)
    assert features.feature_value(db, "pr_1", features.RELEASES) is False
    assert db.query_one("SELECT id FROM releases WHERE id = 'r'") is not None
