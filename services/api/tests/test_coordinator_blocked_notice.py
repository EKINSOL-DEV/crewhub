"""CL-772 (5 of 5): the owner hears, by a browser notification, that the coordinator's own lane has
waited on its terminal for 10 minutes. The lane watch's `blocked_reminder` alert is piece 3's; here
the `lane.alert` event is written by hand, as the lane watch would emit it."""

import json
from datetime import timedelta
from typing import Any

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.domain.notifications import update_prefs
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, to_iso, utcnow


def _alert(
    db: Any,
    name: str,
    kind: str,
    state: str = "suppressed",
    category: str = "question form",
    session: str = "s",
) -> None:
    """A lead-less lane's alert opens `suppressed` (it wakes nobody); a later change of the same row
    emits again with its new `state` (delivered, resolved) or as a cap summary (`held back`)."""
    payload = {
        "id": "lv_0123456789AB",
        "session": session,
        "kind": kind,
        "name": name,
        "state": state,
        "category": category,
    }
    with db.write() as conn:
        conn.execute(
            "INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 'lane.alert', 'watcher', ?)",
            (now_iso(), json.dumps(payload)),
        )


def _stream(db: Any, viewer: str, owner: str | None, notify: bool = True) -> list[dict[str, Any]]:
    flt = EventFilter(
        viewer_id=viewer,
        notify_for=viewer if notify else None,
        owner_settings=Settings.model_construct(owner_user_id=owner) if notify and owner else None,
    )
    return fetch_events(db, after=0, limit=50, flt=flt)[0]


def test_the_owner_alone_hears_the_coordinators_blocked_reminder_once_and_not_under_dnd(
    project_db: Any,
) -> None:
    db = project_db
    now = now_iso()
    with db.write() as conn:
        for who, kind in (("bob", "user"), ("watcher", "agent"), ("other", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (who, kind, who, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('bob', 'admin', ?)", (now,)
        )
        conn.execute("UPDATE agents SET is_coordinator = 1 WHERE principal_id = 'leader'")
        # the coordinator's lane row under another name (piece 3's `is_coordinators_lane`)
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind)"
            " VALUES ('al_1', 'leader', 's', 'coord-pane', 'claude')"
        )
        # an old name of the coordinator (a renamed agent's alias), with no lane row of its own
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('oldname', 'agent', 'oldname', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, disabled, successor_id)"
            " VALUES ('oldname', 's', 'lead', 1, 'leader')"
        )
    _alert(db, "leader", "blocked_reminder")  # the coordinator, 10 minutes: the one notice
    _alert(db, "other", "blocked_reminder")  # another lane: nothing
    _alert(db, "leader", "blocked")  # the coordinator's first blocked alert: nothing
    # the same reminder changing later is no new stretch: one notice, on its opening only
    _alert(db, "leader", "blocked_reminder", state="delivered")
    _alert(db, "leader", "blocked_reminder", state="resolved")
    _alert(db, "leader", "blocked_reminder", state="open", category="held back")
    _alert(db, "coord-pane", "blocked_reminder")  # bound to the coordinator: the notice
    _alert(db, "oldname", "blocked_reminder")  # only an old alias of it: nothing

    owner = _stream(db, "ada", "ada")
    notice = "coordinator_blocked"
    assert [e.get("notify") for e in owner] == [notice, None, None, None, None, None, notice, None]
    # CL-774: a click opens the COORDINATOR's page, also for the lane bound to it as `coord-pane`
    # (no agent has that name); the id rides only beside the notice
    assert [e.get("notifyAgentId") for e in owner] == [
        "leader",
        None,
        None,
        None,
        None,
        None,
        "leader",
        None,
    ]
    assert owner[6]["payload"]["name"] == "coord-pane"
    assert all(("notifyAgentId" in e) == (e.get("notify") == notice) for e in owner)
    # everything else of the owner's stream is what it was without the owner's notice
    without = _stream(db, "ada", None)
    ours = ("notify", "notifyAgentId")
    assert [{k: v for k, v in e.items() if k not in ours} for e in owner] == [
        {k: v for k, v in e.items() if k not in ours} for e in without
    ]
    # another admin's stream, and a stream without notify=1, are byte for byte as before
    assert json.dumps(_stream(db, "bob", "ada")) == json.dumps(_stream(db, "bob", None))
    assert json.dumps(_stream(db, "ada", "ada", notify=False)) == json.dumps(
        _stream(db, "ada", None, notify=False)
    )
    # do-not-disturb silences it, and so does the owner's switch
    update_prefs(db, "ada", dnd_until=to_iso(utcnow() + timedelta(hours=1)))
    assert [e.get("notify") for e in _stream(db, "ada", "ada")] == [None] * 8
    update_prefs(db, "ada", dnd_until=None, types={"coordinator_blocked": False})
    assert [e.get("notify") for e in _stream(db, "ada", "ada")] == [None] * 8
