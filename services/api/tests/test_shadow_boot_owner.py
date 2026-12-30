"""One comparison worker cannot interrupt or complete another worker's window."""

import sqlite3
from contextlib import closing

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import MIGRATIONS_DIR
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.tx import write_tx

REPORT = "release-report"
WATCHDOG = "watchdog-nudge"


def good_boot(db: Database) -> int:
    boot = ev.start_boot(db)
    samples = [
        ev.Result(WATCHDOG, hook, kind, "equal")
        for hook, kinds in ev.REQUIRED_COVERAGE.items()
        for kind in kinds
    ]
    ev.record_batch(db, boot, samples, stop=True)
    return boot


def test_an_interleaved_report_run_does_not_change_a_watchdog_observation(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = project_db
    first = good_boot(db)
    ev.start_boot(db, owner=REPORT)  # a crashed report run
    live = ev.start_boot(db)
    read = ev.window

    def moving(reader: Database, running: int) -> ev.Window:
        result = read(reader, running)
        report = ev.start_boot(db, owner=REPORT)
        ev.record_batch(
            db, report, [ev.Result(REPORT, "compose", "full", "differ")], owner=REPORT, stop=True
        )
        ev.record_batch(db, report, [], [(REPORT, "queue_full", "2026-03-01")], owner=REPORT)
        return result

    monkeypatch.setattr(ev, "window", moving)
    window = ev.observed_window(db, live, 0)
    assert window is not None and window.ready and window.start_boot == first
    assert ev.observed_window(db, ev.start_boot(db, owner=REPORT), 0) is None
    ev.start_boot(db)  # an empty watchdog boot still breaks the window
    assert ev.observed_window(db, live, 0) is None
    assert not read(db, ev.start_boot(db)).ready


def test_a_report_cannot_take_ownership_or_finish_a_watchdog_run(project_db: Database) -> None:
    db = project_db
    good_boot(db)
    report = ev.start_boot(db, owner=REPORT)
    assert not ev.window(db, report).ready
    with pytest.raises(sqlite3.IntegrityError, match="owner cannot change"), db.write() as conn:
        conn.execute(
            "UPDATE builtin_shadow_boots SET feature_id = ? WHERE boot_id = ?", (WATCHDOG, report)
        )
    with pytest.raises(ValueError, match="owner"):
        ev.record_batch(db, report, [], stop=True)
    with pytest.raises(ValueError, match="owner"), write_tx(db) as tx:
        ev.stop_boot(tx, report)
    (boot,) = db.query("SELECT stopped_at FROM builtin_shadow_boots WHERE boot_id = ?", (report,))
    assert boot["stopped_at"] is None
    assert ev.window(db).ready


@pytest.mark.parametrize("kind", ["result", "case", "skip", "taint"])
def test_a_mixed_batch_rolls_back_its_counts_and_stop(project_db: Database, kind: str) -> None:
    db = project_db
    boot = ev.start_boot(db)
    wrong = ev.Result(REPORT, "compose", "full", "differ", "a" * 64)
    with pytest.raises(sqlite3.IntegrityError, match="another boot"):
        if kind == "case":
            with write_tx(db) as tx:
                ev.add_case(tx, boot, wrong)
        else:
            samples = [ev.Result(WATCHDOG, "compose_nudge", "stall", "equal")]
            if kind == "result":
                samples.append(wrong)
            ev.record_batch(
                db,
                boot,
                samples,
                [(REPORT, "budget", "2026-03-01")] if kind == "taint" else [],
                [(REPORT, "compose", "full", "2026-03-01", 1)] if kind == "skip" else [],
                stop=True,
            )
    assert not db.query("SELECT boot_id FROM builtin_shadow")
    assert not db.query("SELECT boot_id FROM builtin_shadow_cases")
    assert not db.query("SELECT boot_id FROM builtin_shadow_taints")
    assert not db.query("SELECT boot_id FROM builtin_shadow_boots WHERE stopped_at IS NOT NULL")


def test_upgrade_preserves_even_empty_watchdog_runs_and_freezes_unmatched_counts() -> None:
    # 120 adds release columns only. Run the two real evidence migrations around old data.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript((MIGRATIONS_DIR / "119_builtin_shadow.sql").read_text())
        conn.executemany(
            "INSERT INTO builtin_shadow_boots (started_at, stopped_at) VALUES (?, ?)",
            [("a", "b"), ("c", None)],
        )
        conn.execute(
            "INSERT INTO builtin_shadow VALUES ('release-report','h','k','equal','2026-03-01',1,5)"
        )
        conn.executescript((MIGRATIONS_DIR / "121_shadow_boot_owner.sql").read_text())
        assert conn.execute(
            "SELECT boot_id, started_at, stopped_at, feature_id FROM builtin_shadow_boots ORDER BY boot_id"
        ).fetchall() == [(1, "a", "b", WATCHDOG), (2, "c", None, WATCHDOG)]
        with pytest.raises(sqlite3.IntegrityError, match="another boot"):
            conn.execute("UPDATE builtin_shadow SET count = count + 1")
        assert conn.execute("SELECT count FROM builtin_shadow").fetchall() == [(5,)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
