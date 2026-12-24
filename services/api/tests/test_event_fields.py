"""What an event of a project, a repository or a label says, per reader and per road.

Whoever may open the project history gets the values there and in the events. Everybody else gets which fields changed, and the ids."""

import json

import pytest

from crewhub_loops.api.serializers import envelopes
from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.contracts.events import EVENT_TYPES, FEED_TYPES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.event_visibility import HISTORY_GROUPS, SAID_TO_ALL
from crewhub_loops.hooks.events import EVENT_HOOKS
from owner_id import OWNER_ID
from test_event_visibility import TS, VIEWERS, _database

GROUPS = tuple(t for t in EVENT_TYPES if t.startswith(HISTORY_GROUPS))
VALUES = {"old": {"description": "before"}, "new": {"description": "after"}}
SAID = {"changed": ["description"], "slug": "acme-map", "repoId": "rp_1", "labelId": "lb_1"}
WRITTEN = {**SAID, **VALUES, "fullName": "acme/before", "leadId": "boss", "notDecided": "before"}


def _filled() -> Database:
    db = _database()
    with db.write() as conn:
        for kind in GROUPS:
            conn.execute(
                "INSERT INTO events (ts, type, project_id, actor_id, payload) VALUES (?, ?, 'pr_X', ?, ?)",
                (TS, kind, OWNER_ID, json.dumps(WRITTEN)),
            )
    return db


@pytest.mark.parametrize("name", list(VIEWERS))
def test_the_list_and_the_stream_give_the_values_to_whoever_may_open_the_history(name: str) -> None:
    viewer = VIEWERS[name]
    flt = EventFilter(viewer_id=viewer.id, maker_id=viewer.maker, operator=viewer.operator)
    sent, _ = fetch_events(_filled(), after=0, limit=100, flt=flt)  # both roads read here
    assert [e["type"] for e in sent] == list(GROUPS)  # that something changed is told to each
    for event in sent:
        assert event["payload"] == (WRITTEN if name == "admin" else SAID), event["type"]


def test_the_activity_feed_builds_its_rows_with_the_same_rule() -> None:
    assert not FEED_TYPES & set(GROUPS)  # none is a row today; the rule holds if one becomes one
    db = _filled()
    rows = db.query("SELECT * FROM events ORDER BY seq")
    for viewer, said in ((OWNER_ID, WRITTEN), ("bob", SAID), ("boss", SAID)):
        assert all(e.payload == said for e in envelopes(db, rows, "", viewer_id=viewer)), viewer


def test_an_account_that_is_no_admin_any_more_gets_the_fields_only() -> None:
    db = _filled()
    flt = EventFilter(viewer_id="ann")
    assert fetch_events(db, after=0, limit=1, flt=flt)[0][0]["payload"] == WRITTEN
    for change in ("role = 'member'", "role = 'admin', disabled = 1"):
        with db.write() as conn:
            conn.execute(f"UPDATE users SET {change} WHERE principal_id = 'ann'")
        assert fetch_events(db, after=0, limit=1, flt=flt)[0][0]["payload"] == SAID, change


def test_an_event_about_a_link_never_says_its_address() -> None:
    db = _database()
    said = {"linkId": "ln_1", "type": "github"}
    with db.write() as conn:
        conn.execute(
            "INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'link.updated', ?, ?)",
            (TS, OWNER_ID, json.dumps({**said, "ref": "https://example.com/old"})),
        )
    for viewer in (OWNER_ID, "bob", "boss"):
        [sent], _ = fetch_events(db, after=0, limit=1, flt=EventFilter(viewer_id=viewer))
        assert sent["payload"] == said, viewer
        rows = db.query("SELECT * FROM events")
        assert [e.payload for e in envelopes(db, rows, "", viewer_id=viewer)] == [said]


def test_a_ticket_event_keeps_its_values_and_no_plugin_code_runs_for_on_event() -> None:
    db = _database()  # the web reads the two milestones of a moved ticket from the event
    moved = {"changed": ["milestone"], "milestone": {"old": "ms_1", "new": "ms_2"}}
    with db.write() as conn:
        conn.execute(
            "INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'ticket.updated', ?, ?)",
            (TS, OWNER_ID, json.dumps(moved)),
        )
    assert (
        fetch_events(db, after=0, limit=1, flt=EventFilter(viewer_id="bob"))[0][0]["payload"]
        == moved
    )
    # `after_event` gets the payload of the stream: test_plugin_after_events holds what is in it
    assert [h.name for h in EVENT_HOOKS if "payload" in h.args] == ["after_event"]
    assert not {"old", "new"} & SAID_TO_ALL
