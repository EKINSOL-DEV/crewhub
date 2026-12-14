"""CL-724: a feature an admin switches sends `feature.updated`, so a second admin's open screen is not late. A project
feature names its project; an installation feature has none. The event carries the key and the revision, never the value;
an unchanged value sends none; only an enabled human admin's stream carries it (`ADMIN_EVENT_TYPES`). In memory."""

import json
from typing import Any

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features
from crewhub_loops.timeutil import now_iso


def _events(db: Database) -> list[tuple[str | None, dict[str, Any]]]:
    return [
        (r["project_id"], json.loads(r["payload"]))
        for r in db.conn.execute(
            "SELECT project_id, payload FROM events WHERE type = 'feature.updated' ORDER BY seq"
        )
    ]


def _stream(db: Database, viewer: str) -> list[str]:
    envelopes, _ = fetch_events(db, after=0, limit=100, flt=EventFilter(viewer_id=viewer))
    return [e["type"] for e in envelopes]


def _global_revision(db: Database) -> int:
    return features.get_global_feature(db, features.BUBBLES).revision


def test_an_admins_own_project_save_sends_the_event(project_db: Database) -> None:
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    assert _events(project_db) == [("pr_1", {"key": "releases", "revision": 1})]


def test_an_installation_save_sends_the_event_without_a_project(project_db: Database) -> None:
    before = features.get_global_feature(project_db, features.BUBBLES)
    features.set_global_feature(
        project_db,
        None,
        features.BUBBLES,
        not before.value,
        revision=before.revision,
        actor_id="ada",
        owner_user_id="ada",
    )
    assert _events(project_db) == [(None, {"key": "bubbles", "revision": before.revision + 1})]


def test_an_unchanged_value_sends_no_event(project_db: Database) -> None:
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    features.set_feature(project_db, None, "alpha", "releases", True, revision=1, actor_id="ada")
    same = features.get_global_feature(project_db, features.BUBBLES)
    features.set_global_feature(
        project_db,
        None,
        features.BUBBLES,
        same.value,
        revision=same.revision,
        actor_id="ada",
        owner_user_id="ada",
    )
    assert _events(project_db) == [("pr_1", {"key": "releases", "revision": 1})], (
        "only the first project save changed a value; both saves of the same value sent none"
    )
    assert _global_revision(project_db) == same.revision + 1, (
        "the revision still moves (on purpose)"
    )


def test_a_non_admins_stream_carries_neither(project_db: Database) -> None:
    with project_db.write() as conn:
        now = now_iso()
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('bob', 'user', 'bob', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('bob', 'member', ?)", (now,)
        )
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    flag = features.get_global_feature(project_db, features.BUBBLES)
    features.set_global_feature(
        project_db,
        None,
        features.BUBBLES,
        not flag.value,
        revision=flag.revision,
        actor_id="ada",
        owner_user_id="ada",
    )
    assert _stream(project_db, "ada").count("feature.updated") == 2, "the admin's stream has both"
    assert "feature.updated" not in _stream(project_db, "bob"), "a member's stream has neither"
