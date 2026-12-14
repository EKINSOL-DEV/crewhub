"""CL-625: a new episode after a herdr counter restart never shares its number (so its alert key and its marks) with an episode of the same lane from before. In memory: the lane
watch's `ingest` is fed observations, the lane tables are the real ones. THREAT MODEL: an honest fault (a herdr restart), not hostile input. THE INVARIANT: a real alert of a new
episode is never skipped because an old episode had the same number, and no alert is opened twice."""

from datetime import timedelta

from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lane_marks, lanes
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import to_iso
from owner_id import OWNER_ID
from test_lane_pane_gone import T0, world

LANE = ("acme-ops", "acme", "keep")


def put(db: Database, at: int, seq: int, status: str) -> None:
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
    assert (
        lanes.ingest(db, None, "team-probe", batch, owner_user_id=OWNER_ID, now=when).accepted == 1
    )


def blocked_alerts(db: Database) -> list[int]:
    return [
        int(r["episode_seq"])
        for r in db.query(
            "SELECT episode_seq FROM lane_alerts WHERE kind = 'blocked' ORDER BY display_seq"
        )
    ]


def test_a_new_episode_after_a_herdr_restart_opens_its_alert_even_when_its_number_was_used() -> (
    None
):
    db = world()
    with (
        db.write() as conn
    ):  # the owner is an enabled admin: a fresh install's wakes switch (nudge) counts
        conn.execute(f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)", (to_iso(T0),))  # fmt: skip
    put(db, 0, 120, "blocked")  # an episode numbered 120 ...
    put(db, 40, 121, "blocked")  # ... confirmed: its blocked alert is opened
    assert blocked_alerts(db) == [120]

    put(db, 50, 3, "working")  # herdr restarted: its counter starts again (CL-623 accepts it)
    put(db, 100, 120, "blocked")  # a NEW episode whose herdr number is 120 again
    put(db, 110, 121, "blocked")  # confirmed
    new = blocked_alerts(db)
    assert (
        len(new) == 2 and new[0] == 120 and new[1] != 120
    )  # its alert is opened, under a number of its own
    row = db.query_one("SELECT episode_seq FROM lane_observations WHERE name = 'keep'")
    assert row["episode_seq"] == new[1]

    put(db, 120, 122, "blocked")  # the same episode goes on: nothing is opened twice
    assert blocked_alerts(db) == new


def test_an_ack_of_an_old_quiet_episode_does_not_silence_a_new_one_with_the_same_herdr_number() -> (
    None
):
    db = world()
    put(db, 0, 120, "idle")
    with write_tx(db) as tx:
        lane_marks.add_ack(tx, host="acme-ops", session="acme", name="keep", agent_session="s1", episode_seq=120, by=OWNER_ID, now=T0)  # fmt: skip
    put(db, 10, 3, "working")  # herdr restarted
    put(db, 20, 120, "idle")  # a new quiet episode at herdr number 120 again
    number = db.query_one("SELECT episode_seq FROM lane_observations WHERE name = 'keep'")[
        "episode_seq"
    ]
    kwargs = dict(
        host=LANE[0],
        session=LANE[1],
        name=LANE[2],
        agent_session="s1",
        now=T0 + timedelta(seconds=20),
    )
    assert number != 120
    assert lane_marks.active(db, episode_seq=number, **kwargs) is None  # type: ignore[arg-type]
    assert lane_marks.active(db, episode_seq=120, **kwargs) == "acked"  # type: ignore[arg-type]
