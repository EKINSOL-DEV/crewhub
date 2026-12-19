"""CL-580: a lane row stops naming a pane the host's listing no longer has. In memory: the lane watch's `ingest` is fed batches (a full sweep of an ok session, a failed session, a partial batch),
the lane rows are the real table. Only a successful, full listing that lacks the lane clears the pane the host itself saw, in one audited write; a failed or partial read clears nothing; a lane that
was started again into another pane keeps it; the export then leaves a disabled lane out with the CL-573 line."""

import logging
from datetime import timedelta

import pytest

from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import export, lanes
from crewhub_loops.timeutil import to_iso, utcnow
from owner_id import OWNER_ID
from world_db import migrated

T0 = utcnow() - timedelta(minutes=10)


def world(
    labels: tuple[tuple[str, str], ...] = (("host_a", "acme-ops"), ("host_b", "mac")),
) -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    now = to_iso(utcnow())
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("team-probe", "agent"),
            ("acc4", "agent"),
            ("keep", "agent"),
            ("moved", "agent"),
            ("live", "agent"),
            ("lost", "agent"),
            ("abroad", "agent"),
            ("nohost", "agent"),
            ("old", "agent"),
            ("oldabroad", "agent"),
            ("oldmoved", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        for pid, role, disabled in (
            ("team-probe", "probe", 0),
            ("acc4", "lead", 1),
            ("keep", "lead", 0),
            ("moved", "lead", 0),
            ("live", "lead", 0),
            ("lost", "lead", 0),
            ("abroad", "lead", 0),
            ("nohost", "lead", 0),
            ("old", "lead", 0),
            ("oldabroad", "lead", 0),
            ("oldmoved", "lead", 0),
        ):
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 'acme', ?, ?)",
                (pid, role, disabled),
            )
        for (
            host_id,
            label,
        ) in labels:  # CL-768: host_a is THE local host (this install's computer, a live key)
            conn.execute(
                "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, ?, ?)",
                (host_id, label, int(host_id == "host_a"), now),
            )
            conn.execute(
                "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES (?, ?, ?, ?)",
                (f"fp_{host_id}", host_id, f"digest_{host_id}", now),
            )
        for name, pane, host_id in (
            ("acc4", "w1E:p1", "host_a"),
            ("keep", "w1E:p2", "host_a"),
            ("moved", "w1E:p9", "host_a"),  # started again into p9 (the host last saw it in p3)
            ("live", "w1E:p4", "host_a"),
            ("lost", None, "host_a"),
            ("abroad", "w1E:p7", "host_b"),  # a lane of ANOTHER computer
            ("nohost", "w1E:p8", None),  # a lane with no computer at all
            ("old", "w1E:p6", "host_a"),  # went gone BEFORE the pane was cleared on the transition
            ("oldabroad", "w1E:p10", "host_b"),
            ("oldmoved", "w1E:p12", "host_a"),  # the gone observation says p11
        ):
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, host_id)"
                " VALUES (?, ?, 'acme', ?, 'claude', ?, ?)",
                (f"ln_{name}", name, name, pane, host_id),
            )
        for name in ("live", "lost"):  # both leads have run (a start answered ok)
            conn.execute(
                "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, answered_at, answer)"
                f" VALUES (?, ?, '{OWNER_ID}', ?, ?, 'ok')",
                (f"lsr_{name}", name, now, now),
            )
    return db


def sweep(
    db: Database,
    at: int,
    seen: dict[str, str],
    *,
    full: bool = True,
    ok: bool = True,
    host: str = "acme-ops",
) -> None:
    when = T0 + timedelta(seconds=at)
    observed = [
        ObservedLane(
            session="acme", name=n, pane=p, status="idle", seq=at, observed_at=to_iso(when)
        )
        for n, p in seen.items()
    ]
    batch = LaneObservations(
        host=host, sweep_at=to_iso(when), sweep_ms=5, full=full,  # type: ignore[arg-type]
        sessions=[ObservedSession(session="acme", ok=ok, error=None if ok else "list_failed", lanes=len(observed))], lanes=observed,
    )  # fmt: skip
    lanes.ingest(db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=when)


def pane(db: Database, name: str) -> str | None:
    row = db.query_one("SELECT pane FROM agent_lanes WHERE agent_id = ?", (name,))
    assert row is not None
    return row["pane"]


def test_a_pane_the_host_reports_gone_is_cleared_and_a_failed_listing_clears_nothing() -> None:
    db = world()
    sweep(
        db,
        10,
        {
            "acc4": "w1E:p1",
            "keep": "w1E:p2",
            "moved": "w1E:p3",
            "live": "w1E:p4",
            "abroad": "w1E:p7",
            "nohost": "w1E:p8",
        },
    )
    assert (pane(db, "acc4"), pane(db, "keep")) == ("w1E:p1", "w1E:p2")
    sweep(
        db, 20, {"keep": "w1E:p2"}, ok=False
    )  # the listing of the session FAILED: omission is not gone
    sweep(db, 30, {"keep": "w1E:p2"}, full=False)  # a partial batch: the same
    assert pane(db, "acc4") == "w1E:p1" and pane(db, "moved") == "w1E:p9"
    sweep(db, 40, {"keep": "w1E:p2"})  # a successful full listing without acc4 and moved
    assert pane(db, "acc4") is None and pane(db, "keep") == "w1E:p2"
    assert pane(db, "moved") == "w1E:p9", (
        "the pane the host saw was p3: the lane's own new pane stays"
    )
    assert (pane(db, "abroad"), pane(db, "nohost")) == ("w1E:p7", "w1E:p8"), (
        "the probe of acme-ops never clears a lane of another computer, or of none"
    )
    audits = [
        dict(r)
        for r in db.query(
            "SELECT actor_id, action, target_id, evidence FROM audit_entries WHERE action = 'lanes.pane_gone'"
        )
    ]
    assert (
        sorted(a["target_id"] for a in audits) == ["ln_acc4", "ln_live"]
        and {a["actor_id"] for a in audits} == {"team-probe"}
        and "w1E:p1" in next(a for a in audits if a["target_id"] == "ln_acc4")["evidence"]
    )
    sweep(db, 50, {"keep": "w1E:p2"})  # the same again: nothing more is written
    assert (
        db.query_one("SELECT COUNT(*) AS n FROM audit_entries WHERE action = 'lanes.pane_gone'")[
            "n"
        ]
        == 2
    )  # type: ignore[index]
    # the export now leaves the disabled lane out with the CL-573 line
    assert "left out: acme/acc4: no pane (disabled)" in export.load(db, to_iso(utcnow())).left_out
    # an ENABLED lead that has run, whose pane the host reported gone, is left out with the time; one that was never reported gone still refuses
    gone_at = db.query_one(
        "SELECT ts FROM audit_entries WHERE action = 'lanes.pane_gone' AND target_id = 'ln_live'"
    )["ts"]  # type: ignore[index]
    inventory = export.load(db, to_iso(utcnow()))
    assert f"left out: acme/live: no pane (gone since {gone_at})" in inventory.left_out
    assert not any("/lost:" in line for line in inventory.left_out)
    _, problems = export.render_tsv(inventory)
    refused = {(p["key"], p["field"], p["reason"]) for p in problems if p["key"].endswith("lost")}
    assert ("acme/lost", "pane", "missing") in refused, problems
    assert not any(p["key"].endswith("live") for p in problems)
    # CL-580 follow-up: observations that were ALREADY gone (an earlier release marked them without clearing the row)
    sweep(
        db, 60, {"keep": "w1E:p2", "old": "w1E:p6", "oldabroad": "w1E:p10", "oldmoved": "w1E:p11"}
    )
    with db.write() as w:
        w.execute(
            "UPDATE lane_observations SET status = 'gone', state_class = 'gone' WHERE name LIKE 'old%'"
        )
    sweep(db, 70, {"keep": "w1E:p2"}, ok=False)  # a failed listing: nothing
    sweep(db, 75, {"keep": "w1E:p2"}, full=False)  # a partial batch: nothing
    assert (pane(db, "old"), pane(db, "oldabroad"), pane(db, "oldmoved")) == (
        "w1E:p6",
        "w1E:p10",
        "w1E:p12",
    )
    sweep(db, 80, {"keep": "w1E:p2"})  # the next successful full listing
    assert pane(db, "old") is None, "cleared"
    assert (pane(db, "oldabroad"), pane(db, "oldmoved")) == ("w1E:p10", "w1E:p12"), (
        "another computer; another pane"
    )
    sweep(db, 90, {"keep": "w1E:p2"})  # again: nothing more
    assert [
        r["target_id"]
        for r in db.query(
            "SELECT target_id FROM audit_entries WHERE action = 'lanes.pane_gone' AND target_id = 'ln_old'"
        )
    ] == ["ln_old"]
    assert (
        db.query_one("SELECT COUNT(*) AS n FROM audit_entries WHERE action = 'lanes.pane_gone'")[
            "n"
        ]
        == 3
    )  # type: ignore[index]


def test_a_lane_whose_herdr_counter_restarted_is_accepted_and_a_replay_is_still_refused() -> None:
    """CL-623: the same pane and agent session with a LOWER seq and a newer time is herdr's counter starting again (production kept
    refusing 12 such lanes every sweep after a reboot). It is accepted, its confirmation clocks start again and it gets the short grace;
    an older time is still a replay and is refused."""

    def put(db: Database, at: int, seq: int, status: str = "idle") -> int:
        when = T0 + timedelta(seconds=at)
        row = ObservedLane(
            session="acme",
            name="keep",
            pane="w1E:p2",
            agent_session="s1",
            status=status,  # type: ignore[arg-type]
            seq=seq,
            observed_at=to_iso(when),
        )
        batch = LaneObservations(
            host="acme-ops", sweep_at=to_iso(when), sweep_ms=5, sessions=[ObservedSession(session="acme", ok=True, lanes=1)], lanes=[row]  # type: ignore[arg-type]
        )  # fmt: skip
        return lanes.ingest(
            db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=when
        ).accepted

    db = world()
    assert put(db, 10, 5000) == 1
    assert put(db, 20, 7) == 1  # seq far lower, newer time: a restart
    row = db.query_one(
        "SELECT seq, hold_reason, status_since FROM lane_observations WHERE name = 'keep'"
    )
    assert (row["seq"], row["hold_reason"], row["status_since"]) == (
        7,
        "compact",
        to_iso(T0 + timedelta(seconds=20)),
    )
    assert put(db, 15, 3) == 0  # an older time with a lower seq: a replay
    assert db.query_one("SELECT seq FROM lane_observations WHERE name = 'keep'")["seq"] == 7
    assert (
        put(db, 25, 8) == 1
    )  # the counter runs on: a sighting of the same state counts (class_obs 2)
    assert (
        db.query_one("SELECT class_obs FROM lane_observations WHERE name = 'keep'")["class_obs"]
        == 2
    )
    assert (
        put(db, 30, 2, "unknown") == 1
    )  # a restart that is an unreadable `unknown` (the early branch) resets the clocks too
    row = db.query_one(
        "SELECT status, seq, class_obs, status_since FROM lane_observations WHERE name = 'keep'"
    )
    assert (row["status"], row["seq"], row["class_obs"], row["status_since"]) == (
        "unknown",
        2,
        1,
        to_iso(T0 + timedelta(seconds=30)),
    )
    assert db.query_one("SELECT count(*) AS n FROM lane_alerts")["n"] == 0


@pytest.mark.parametrize("host", ["acme-ops", "web.office", "prod-host", "anything-else"])
def test_cl768_the_watcher_clears_only_lanes_of_this_installs_computer_whatever_its_name(
    host: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-768 (one device; it replaces CL-714's label match): the watcher's name decides nothing. A lane is cleared only
    when its own `host_id` is this install's working host (host_a); a lane of another recorded host is never cleared,
    and nothing is logged."""
    monkeypatch.setattr(lanes, "_NO_WORKING_SAID", [])
    db = world()
    caplog.set_level(logging.WARNING, logger="crewhub_loops.domain.lanes")
    sweep(db, 10, {"acc4": "w1E:p1", "keep": "w1E:p2", "abroad": "w1E:p7"}, host=host)
    sweep(db, 20, {"keep": "w1E:p2"}, host=host)  # acc4 and abroad gone from a full, ok listing
    assert pane(db, "acc4") is None
    assert pane(db, "abroad") == "w1E:p7", "a lane of another computer is never cleared"
    assert [r for r in caplog.records if r.name == "crewhub_loops.domain.lanes"] == []


def test_cl768_with_no_working_host_nothing_is_cleared_and_it_is_said_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No local host that can work (its keys revoked): no lane is cleared, and ONE log line says the clean-up is off."""
    monkeypatch.setattr(lanes, "_NO_WORKING_SAID", [])
    db = world()
    with db.write() as conn:
        conn.execute(
            "UPDATE host_keys SET revoked_at = ? WHERE host_id = 'host_a'", (to_iso(utcnow()),)
        )
    caplog.set_level(logging.WARNING, logger="crewhub_loops.domain.lanes")
    sweep(db, 10, {"acc4": "w1E:p1", "keep": "w1E:p2"})
    sweep(db, 20, {"keep": "w1E:p2"})
    sweep(db, 30, {"keep": "w1E:p2"})
    assert pane(db, "acc4") == "w1E:p1"
    lines = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.domain.lanes"]
    assert len(lines) == 1 and "the clean-up of dead panes is OFF" in lines[0], lines
