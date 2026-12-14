"""CL-776 piece E: on the service road the lane watch FOLLOWS the server's sessions (`CHL_LANE_FOLLOW=server`, set by both unit files) instead of
a fixed `CHL_LANE_SESSIONS=default`: a lead's or project's session the server names in its answer is watched from the next sweep on.

In memory: the real migrations and the real `ingest` (CL-735's world: leads, a router, projects, a disabled, an external and an archived one)
answer the watcher's own code (loaded as a module, its `main` does not run). No process, no herdr, no network.
Proven: a fitting session is added and said once, then the server names nothing more; a name the rule never takes and the cap are told, never
watched; without the setting nothing changes (CL-735); a typo in the setting is a configuration error; both units set it."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from test_lane_watch_pinned_to_the_contract import load_lane_watch
from test_unwatched_sessions import WATCHED, Journal, put, world

ROOT = Path(__file__).resolve().parents[3]


def follower(watch: Any, db: Any, *, follow: bool) -> Any:
    """The watcher with a `put` that is the real server: the batch names what the watcher watches now."""

    def answer(_body: dict) -> dict:
        return put(db, list(w.sessions)).model_dump(by_alias=True, mode="json")

    w = watch.Watcher(
        sessions=[WATCHED], host="host-a", herdr=None, put=answer, spool=SimpleNamespace(rows=0),
        rules=None, mono=lambda: 1000.0, wall=lambda: 1.8e9, follow=follow,
    )  # fmt: skip
    return w


def test_the_watch_follows_the_servers_sessions_and_says_each_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch = load_lane_watch()
    journal = Journal(watch, monkeypatch)
    w = follower(watch, world(), follow=True)
    assert w.sendable({"host": "host-a"}) == "ok"
    assert w.sessions == [
        WATCHED,
        "harbor-work",
        "night-shift",
        "studio",
    ]  # a project's, a router's, a lead's; never disabled, external or archived
    assert watch.lane_sweep.due_sessions(w.memo, w.sessions, 1.8e9) == w.sessions, (
        "the next sweep lists them"
    )
    added = [line for line in journal.lines if "watched from now on" in line]
    assert len(added) == 3 and [
        line for line in journal.lines if "'Acme.Team'" in line and "NEVER" in line
    ]
    journal.lines.clear()
    for _ in range(
        3
    ):  # the server now names only the name the rule never takes: nothing new is said or added
        assert w.sendable({"host": "host-a"}) == "ok"
    assert w.sessions == [WATCHED, "harbor-work", "night-shift", "studio"] and journal.lines == []


def test_the_cap_is_kept_and_the_left_over_session_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    watch = load_lane_watch()
    journal = Journal(watch, monkeypatch)
    extra = tuple((f"lead-x{n}", f"team-{n}", "lead", 0, 0) for n in range(6))
    w = follower(watch, world(extra), follow=True)
    w.sendable({"host": "host-a"})
    assert len(w.sessions) == watch.MAX_SESSIONS
    left = [
        line for line in journal.lines if f"the most sessions it can ({watch.MAX_SESSIONS})" in line
    ]
    assert len(left) == 3 + 6 - (watch.MAX_SESSIONS - 1)  # 9 fitting names, 7 free slots


def test_without_the_setting_nothing_is_added_and_a_typo_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch = load_lane_watch()
    Journal(watch, monkeypatch)
    w = follower(watch, world(), follow=False)
    w.sendable({"host": "host-a"})
    assert w.sessions == [WATCHED]
    assert (
        watch.follow_wanted({}) is False
        and watch.follow_wanted({"CHL_LANE_FOLLOW": "server"}) is True
    )
    for typo in ("Server", "yes", " server", "on"):
        with pytest.raises(watch.ConfigProblem):
            watch.follow_wanted({"CHL_LANE_FOLLOW": typo})


def test_both_service_units_turn_following_on() -> None:
    unit = (ROOT / "infra/service/crewhub-lane-watch.service").read_text()
    plist = (ROOT / "infra/service/launchd/dev.crewhub.lane-watch.plist").read_text()
    assert "\nEnvironment=CHL_LANE_FOLLOW=server\n" in unit
    assert "<key>CHL_LANE_FOLLOW</key>\n    <string>server</string>" in plist
