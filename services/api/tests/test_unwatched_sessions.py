"""CL-735: a session the server knows from its agents or projects that the lane watch does not watch is NAMED, once, in the watch's journal.

The coordinator's yes came with conditions, each pinned here (in memory: the real migrations on an in-memory database, the real `ingest`, the watcher's
own code loaded as a module with a recording log; no process, no herdr, no network):
  (a) the answer to the watch's PUT carries ONLY session names the server knows from agents (an enabled, not external lead or router) or projects (not
      archived) that the batch does not name: never an agent, a project or a host;
  (b) each name matches a session name's rule, and the list is capped (at most UNWATCHED_MAX, sorted, the rest a count);
  (c) the watch logs each name ONCE when the set changes, never every sweep, with the rule's reason for a name it can never accept;
  (d) the lane-watch key gets no new route and no new right, and the answer has no other new field;
and the ticket's own rows: a known session outside the list gives its line, one inside it gives none, and the watch's watched set and exit are unchanged.
"""

import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.contracts.lanes import (
    UNWATCHED_MAX,
    LaneObservations,
    LaneObservationsResult,
    ObservedSession,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lanes
from crewhub_loops.timeutil import to_iso, utcnow
from owner_id import OWNER_ID
from test_lane_watch_pinned_to_the_contract import load_lane_watch
from world_db import migrated

ROOT = Path(__file__).resolve().parents[3]
NOW = utcnow() - timedelta(minutes=5)
WATCHED = "acme"


def world(extra: tuple[tuple[str, str, str, int, int], ...] = ()) -> Database:
    """Agents (id, session, role, disabled, external) and three projects, on an in-memory database made by the real migrations."""
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    now = to_iso(utcnow())
    agents = (
        (
            "lane-watch",
            "probe-only",
            "probe",
            0,
            0,
        ),  # the key that PUTs (a probe: its session is a placeholder)
        ("lead-one", WATCHED, "lead", 0, 0),  # watched
        ("lead-two", "studio", "lead", 0, 0),  # known, NOT watched
        ("postman", "night-shift", "router", 0, 0),  # a router's session counts too
        (
            "team-probe",
            "probe-only",
            "probe",
            0,
            0,
        ),  # a probe's session is a placeholder: never named
        ("old-lead", "old-session", "lead", 1, 0),  # disabled: never named
        ("outside-bot", "bot-session", "lead", 0, 1),  # external: never named
        ("dotted-lead", "Acme.Team", "lead", 0, 0),  # rule 1 takes it, the watch's rule never can
        ("broken-lead", "bad name", "lead", 0, 0),  # fails the session name's rule: never sent
        *extra,
    )
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'Owner', ?)",
            (OWNER_ID, now),
        )
        for pid, session, role, disabled, external in agents:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (pid, f"Display {pid}", now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, disabled, external) VALUES (?, ?, ?, ?, ?)",
                (pid, session, role, disabled, external),
            )
        for pid, slug, key, session, archived in (
            ("pr_1", "harbor", "HB", "harbor-work", None),  # a project's fallback session: named
            ("pr_2", "quarry", "QY", None, None),  # no fallback session
            ("pr_3", "relic", "RL", "relic-session", now),  # archived: never named
        ):
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, herdr_session, archived_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'lead-one', ?, ?, ?, ?)",
                (pid, slug, key, f"Project {slug}", session, archived, now, now),
            )
    return db


def put(db: Database, sessions: list[str]) -> LaneObservationsResult:
    batch = LaneObservations(
        host="host-under-test", sweep_at=to_iso(NOW), sweep_ms=5, full=False,  # type: ignore[arg-type]
        sessions=[ObservedSession(session=s, ok=True, lanes=0) for s in sessions], lanes=[],
    )  # fmt: skip
    return lanes.ingest(db, None, "lane-watch", batch, owner_user_id=OWNER_ID, now=NOW)


def test_the_answer_names_only_known_sessions_outside_the_batch() -> None:
    """(a), (b), and the ticket's first two rows: a known session outside the list is named; the watched one is not; a probe's, a disabled agent's, an
    external agent's and an archived project's session never are; a stored name that fails the session rule is never sent."""
    db = world()
    answer = put(db, [WATCHED])
    assert answer.unwatched_sessions == ["Acme.Team", "harbor-work", "night-shift", "studio"]
    assert answer.unwatched_more == 0
    assert put(db, [WATCHED, "studio", "night-shift", "harbor-work"]).unwatched_sessions == [
        "Acme.Team"
    ]
    rule_1 = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    assert all(rule_1.fullmatch(name) for name in answer.unwatched_sessions or [])


def test_the_answer_carries_no_agent_project_or_host_and_no_other_new_field() -> None:
    """(a), (d): the serialized answer has exactly the old three fields and the two new ones, and none of the agents' ids or names, the projects'
    slugs, keys or names, or the batch's host appears in it."""
    db = world()
    wire = put(db, [WATCHED]).model_dump(mode="json", by_alias=True)
    assert set(wire) == {"accepted", "stale", "alerts", "unwatchedSessions", "unwatchedMore"}
    text = json.dumps(wire)
    for never in (
        "lead-two",
        "postman",
        "dotted-lead",
        "Display",
        'harbor"',
        "HB",
        "Project",
        "host-under-test",
        "pr_1",
    ):
        assert never not in text, never


def test_the_list_is_capped_and_the_rest_is_a_count() -> None:
    """(b): at most UNWATCHED_MAX names, sorted, and the count of the rest."""
    many = tuple((f"lead-{n:02d}", f"s{n:02d}", "lead", 0, 0) for n in range(UNWATCHED_MAX + 5))
    answer = put(world(many), [WATCHED])
    names = answer.unwatched_sessions or []
    assert len(names) == UNWATCHED_MAX and names == sorted(names)
    known = 4 + UNWATCHED_MAX + 5  # the four of world() plus the many
    assert answer.unwatched_more == known - UNWATCHED_MAX


def test_a_batch_that_names_no_session_says_nothing() -> None:
    """The spool's count-only batch and the overflow heartbeat name no session: the answer says nothing about what is watched."""
    answer = put(world(), [])
    assert answer.unwatched_sessions is None and answer.unwatched_more == 0


def test_the_lane_watch_key_reaches_no_new_route() -> None:
    """(d): the lane-watch key's routes are exactly what they were (the generated access file is the reviewed picture of every door)."""
    lines = (ROOT / "docs/route-access.txt").read_text().splitlines()
    mine = sorted(
        line.split("\t")[0] + " " + line.split("\t")[1]
        for line in lines
        if line.endswith("\tall") and "\tlane-watch\t" in line
    )
    assert mine == [
        "GET /api/lane-watch/alerts",
        "GET /api/lane-watch/alerts/{ident}",
        "GET /api/lane-watch/state",
        "PUT /api/lane-watch/observations",
    ]


class Journal:
    def __init__(self, watch: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lines: list[str] = []
        monkeypatch.setattr(watch, "log", self.lines.append)


def watcher(watch: Any, answers: list[Any]) -> Any:
    """The watcher's own code, with a `put` that answers from a list, a fake spool and a fake clock."""
    replies = iter(answers)
    return watch.Watcher(
        sessions=[WATCHED], host="host-a", herdr=None, put=lambda _body: next(replies),
        spool=SimpleNamespace(rows=0), rules=None, mono=lambda: 1000.0, wall=lambda: 1.8e9,
    )  # fmt: skip


def test_the_watch_tells_each_name_once_when_the_set_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) and the ticket: each new name once (not at every answer), the rule's reason for a name it can never take, nothing for an answer without the
    field or with None, a count line, and one line when every session is watched again. The watched set and the send's result are unchanged."""
    watch = load_lane_watch()
    journal = Journal(watch, monkeypatch)
    answers = [
        {
            "accepted": 0,
            "stale": 0,
            "alerts": [],
            "unwatchedSessions": ["studio"],
            "unwatchedMore": 0,
        },
        {
            "accepted": 0,
            "stale": 0,
            "alerts": [],
            "unwatchedSessions": ["studio"],
            "unwatchedMore": 0,
        },  # the same set: silent
        {"accepted": 0, "stale": 0, "alerts": []},  # an older server: silent
        {
            "accepted": 0,
            "stale": 0,
            "alerts": [],
            "unwatchedSessions": None,
            "unwatchedMore": 0,
        },  # a batch with no session: silent
        {
            "accepted": 0,
            "stale": 0,
            "alerts": [],
            "unwatchedSessions": ["Acme.Team", "studio"],
            "unwatchedMore": 3,
        },
        {
            "accepted": 0,
            "stale": 0,
            "alerts": [],
            "unwatchedSessions": ["Acme.Team", "studio"],
            "unwatchedMore": 3,
        },  # the same set and count again: silent
        {"accepted": 0, "stale": 0, "alerts": [], "unwatchedSessions": [], "unwatchedMore": 0},
    ]
    w = watcher(watch, answers)
    results = [w.sendable({"host": "host-a"}) for _ in answers]
    assert results == ["ok"] * len(answers)
    assert w.sessions == [WATCHED], "the watched set never changes"
    assert len(journal.lines) == 4, journal.lines
    first, dotted, more, done = journal.lines
    assert (
        "'studio'" in first
        and "no lane of it is watched" in first
        and "CHL_LANE_SESSIONS does not name it" in first
    )
    assert "'Acme.Team'" in dotted and "can NEVER be watched" in dotted
    assert "upper-case letter" in dotted and "a dot" in dotted
    assert more.startswith("and 3 more sessions")
    assert done == "every session the server knows from its agents and projects is watched now"


def test_a_name_the_watch_can_never_accept_says_why() -> None:
    """(c): the reasons, in words: longer than 32, a digit first; a name the rule takes says only that it is not watched."""
    watch = load_lane_watch()
    assert "longer than 32 characters" in watch.unwatched_line("a" * 33)
    assert "does not start with a letter" in watch.unwatched_line("1abc")
    assert "can NEVER" not in watch.unwatched_line("studio")


def test_odd_values_in_the_answer_are_never_printed() -> None:
    """The host's own fence: a value that is not a short printable name, or a count that is not a plain number, is left out (honest mistakes)."""
    watch = load_lane_watch()
    w = watcher(watch, [])
    w.tell_unwatched({"unwatchedSessions": ["a b", "x" * 65, 7, "fine"], "unwatchedMore": True})
    assert w.unwatched == (("fine",), 0)
