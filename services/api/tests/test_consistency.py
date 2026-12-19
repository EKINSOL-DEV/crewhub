"""CL-344: the periodic check of Planned / In Progress / Review tickets against what the lanes really do. In memory; lane rows and
tickets are written directly, the clock is passed in. It only REPORTS: one comment per new finding, no ticket ever moves."""

from datetime import datetime, timedelta

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import consistency
from crewhub_loops.timeutil import to_iso, utcnow
from owner_id import OWNER_ID
from world_db import migrated

NOW = utcnow()


def ago(minutes: int) -> str:
    return to_iso(NOW - timedelta(minutes=minutes))


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("system", "agent"),
            ("w1", "agent"),
            ("w2", "agent"),
            ("w3", "agent"),
            ("w4", "agent"),
            ("w5", "agent"),
        ):
            conn.execute(
                "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, ago(900)),
            )
        conn.execute(
            f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (ago(900),),
        )
        for pid in ("w1", "w2", "w3", "w4", "w5"):
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 'acme', 'lead')",
                (pid,),
            )
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'w5'")
    return db


def lane(db: Database, name: str, status: str, since_min: int, signal: str | None = None) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO lane_observations (host, session, name, pane, status, state_class, episode_seq, seq, observed_at, received_at,"
            " status_since, appeared_at, jobs_state, signal_kind, signal_rule) VALUES ('acme-ops', 'acme', ?, 'w1:p1', ?, ?, 1, 1, ?, ?, ?, ?,"
            " 'known_zero', ?, ?)",
            (
                name,
                status,
                "working" if status == "working" else "quiet",
                ago(0),
                ago(0),
                ago(since_min),
                ago(900),
                signal,
                "usage" if signal else None,
            ),
        )


def ticket(
    db: Database,
    number: int,
    status: str,
    assignee: str | None,
    *,
    waiting: str | None = None,
    changed_min: int = 600,
) -> str:
    ident = f"t{number}"
    with db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, assignee_id, waiting_on_id, created_by, created_at,"
            f" updated_at, status_changed_at) VALUES (?, ?, (SELECT id FROM projects LIMIT 1), ?, 't', 'task', ?, ?, ?, '{OWNER_ID}', ?, ?, ?)",
            (
                ident,
                f"CL-{number}",
                number,
                status,
                assignee,
                waiting,
                ago(changed_min),
                ago(changed_min),
                ago(changed_min),
            ),
        )
    return ident


def comment(db: Database, ticket_id: str, author: str, minutes_ago: int) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text, created_at) VALUES (?, ?, ?, ?, 'normal', '{}', 'x', ?)",
            (
                f"c_{ticket_id}_{minutes_ago}",
                ticket_id,
                f"c_{ticket_id}_{minutes_ago}",
                author,
                ago(minutes_ago),
            ),
        )


def test_a_finding_names_the_project_of_its_ticket() -> None:
    db = seeded()
    ticket(db, 5, "in_progress", None)
    assert [f["project"] for f in consistency.findings(db, NOW)] == ["crewhub-loops"]


def codes(db: Database) -> set[tuple[str, str]]:
    return {(f["key"], f["code"]) for f in consistency.findings(db, NOW)}


def test_each_deviation_is_found_and_a_consistent_board_is_quiet() -> None:
    db = world()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, key, slug, name, lead_id, created_at, updated_at) VALUES ('p1', 'CL', 'crewhub-loops', 'x', 'w1', ?, ?)",
            (ago(900), ago(900)),
        )
    lane(db, "w1", "working", 5)
    lane(db, "w2", "idle", 90)  # idle for 90 minutes
    lane(db, "w3", "blocked", 20, signal="capacity")
    ticket(db, 1, "in_progress", "w1")  # working: fine
    ticket(db, 2, "in_progress", "w2")  # idle and quiet: nobody is on it
    ticket(db, 3, "in_progress", "w3")  # usage limit
    ticket(db, 4, "in_progress", "w4")  # no lane at all, while the lane watch is alive
    ticket(db, 5, "in_progress", None)
    ticket(db, 6, "planned", "w5")  # assignee switched off
    ticket(db, 7, "planned", "w1")  # fine
    r = ticket(db, 8, "review", "w1", waiting=OWNER_ID)
    comment(db, r, OWNER_ID, 10)  # the person answered, the ticket is still in Review
    ticket(db, 9, "review", "w1", waiting=OWNER_ID)  # nobody answered: fine
    assert codes(db) == {
        ("CL-2", "lane_quiet"),
        ("CL-3", "lane_limited"),
        ("CL-4", "lane_missing"),
        ("CL-5", "no_assignee"),
        ("CL-6", "assignee_disabled"),
        ("CL-8", "review_answered"),
    }
    with db.write() as conn:  # a login that expired
        conn.execute("INSERT INTO agent_login_state (agent_id, since) VALUES ('w1', ?)", (ago(3),))
    assert ("CL-1", "needs_login") in codes(db)


def run(db: Database, hours: float) -> dict | None:
    return consistency.run_if_due(db, None, NOW + timedelta(hours=hours), owner_user_id=OWNER_ID)


def comments_total(db: Database) -> int:
    return int(db.query_one("SELECT count(*) AS n FROM comments")["n"])


def switch_comments(db: Database, mode: str) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key, value, revision, updated_at, updated_by)"
            f" VALUES ('consistency_comments', ?, 1, ?, '{OWNER_ID}')"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f'"{mode}"', ago(0)),
        )


def seeded() -> Database:
    db = world()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, key, slug, name, lead_id, created_at, updated_at)"
            " VALUES ('p1', 'CL', 'crewhub-loops', 'x', 'w1', ?, ?)",
            (ago(900), ago(900)),
        )
    return db


def test_with_the_setting_off_a_run_stores_the_report_and_posts_nothing() -> None:
    db = seeded()  # `consistency_comments` is not set at all: the default is off
    ticket(db, 5, "in_progress", None)
    before = db.query_one("SELECT status, assignee_id, version FROM tickets WHERE id = 't5'")
    assert consistency.report(db)["line"] == "Ticket check: not run yet"
    first = run(db, 0)
    assert first is not None and first["count"] == 1
    assert first["line"] == "Ticket check: 1 to look at"
    assert run(db, 0.5) is None  # not due: once an hour
    ticket(db, 6, "in_progress", None)  # a new deviation
    second = run(db, 2)
    assert second is not None and second["count"] == 2  # the report holds everything ...
    assert comments_total(db) == 0  # ... and nothing is posted
    after = db.query_one("SELECT status, assignee_id, version FROM tickets WHERE id = 't5'")
    assert tuple(after) == tuple(before)  # reported, never moved
    switch_comments(db, "off")
    ticket(db, 7, "in_progress", None)
    run(db, 4)
    assert comments_total(db) == 0  # an explicit off is the same


def test_with_the_setting_on_only_new_findings_are_told_ten_at_a_time() -> None:
    db = seeded()
    ticket(db, 5, "in_progress", None)  # wrong before anything is switched on
    run(db, 0)  # the first run only stores
    switch_comments(db, "on")
    ticket(db, 6, "in_progress", None)  # new
    run(db, 2)
    texts = db.query("SELECT ticket_id, author_id, body_text FROM comments")
    assert [(c["ticket_id"], c["author_id"], c["body_text"]) for c in texts] == [
        ("t6", "system", consistency.SENTENCES["no_assignee"])
    ]  # only the new one; t5 (the backlog) is not told
    run(db, 4)  # nothing new: no second comment
    assert comments_total(db) == 1
    with db.write() as conn:  # fixed, then it breaks again: told again
        conn.execute("UPDATE tickets SET assignee_id = 'w1' WHERE id = 't6'")
    run(db, 6)
    with db.write() as conn:
        conn.execute("UPDATE tickets SET assignee_id = NULL WHERE id = 't6'")
    run(db, 8)
    assert db.query_one("SELECT count(*) AS n FROM comments WHERE ticket_id = 't6'")["n"] == 2
    for n in range(10, 35):  # 25 new at once: ten now, ten at the next run, five after
        ticket(db, n, "in_progress", None)
    base = comments_total(db)
    for hours, added in ((10, 10), (12, 10), (14, 5)):
        run(db, hours)
        assert comments_total(db) - base == added
        base = comments_total(db)
    switch_comments(db, "off")  # turned off again: new findings are only in the report
    ticket(db, 40, "in_progress", None)
    run(db, 16)
    assert comments_total(db) == base


def test_a_reset_moment_and_its_lead_run_the_check_between_the_hours() -> None:
    db = seeded()
    ticket(db, 5, "in_progress", None)
    noon = NOW.replace(hour=12, minute=0, second=0, microsecond=0)

    def at(m: datetime, **kw: object) -> dict | None:
        return consistency.run_if_due(db, None, m, owner_user_id=OWNER_ID, **kw)  # type: ignore[arg-type]

    assert at(noon + timedelta(minutes=1), reset_times="14:30") is not None  # the first run
    assert at(noon + timedelta(minutes=20), reset_times="14:30") is None  # not due: nothing at hand
    with_lead = at(noon + timedelta(hours=2, minutes=26), reset_times="14:30")
    assert with_lead is not None  # 14:25, five minutes before the reset, between the hourly runs
    assert at(noon + timedelta(hours=2, minutes=29), reset_times="14:30") is None
    assert (
        at(noon + timedelta(hours=2, minutes=31), reset_times="14:30") is not None
    )  # the reset itself
    assert at(noon + timedelta(hours=2, minutes=35), reset_times="14:30") is None
    assert (
        at(noon + timedelta(hours=2, minutes=40), reset_times="bad,25:99,") is None
    )  # junk is ignored
    assert (
        at(noon + timedelta(hours=3, minutes=40)) is not None
    )  # the hour still runs without the setting
    assert consistency.reset_moments("", 5, noon) == []


def test_the_reset_runs_keep_the_rules_no_repeat_comments_and_a_cap() -> None:
    db = seeded()
    switch_comments(db, "on")
    ticket(db, 5, "in_progress", None)
    noon = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
    kw = {"reset_times": "12:30", "owner_user_id": OWNER_ID}
    consistency.run_if_due(db, None, noon, **kw)  # type: ignore[arg-type]
    for n in range(10, 30):
        ticket(db, n, "in_progress", None)
    consistency.run_if_due(db, None, noon + timedelta(minutes=26), **kw)  # type: ignore[arg-type]
    assert comments_total(db) == 10  # the cap holds on a reset run too
    consistency.run_if_due(db, None, noon + timedelta(minutes=31), **kw)  # type: ignore[arg-type]
    assert comments_total(db) == 20  # the rest, never the same one twice
    consistency.run_if_due(db, None, noon + timedelta(hours=1), **kw)  # type: ignore[arg-type]
    assert comments_total(db) == 20
