"""CL-648: `onboarding._put_meta` writes WHEN into `meta.updated_at`, not the value (a value of "1" used to leave `updated_at = '1'`). In memory."""

from datetime import timedelta

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import onboarding
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import parse_iso, utcnow


def test_a_meta_row_whose_value_is_not_a_time_still_has_the_time_it_was_written_in_updated_at() -> (
    None
):
    db = Database(":memory:")
    migrate(db.conn)
    for value in ("1", "0"):  # the second write takes the conflict branch
        with write_tx(db, None) as tx:
            onboarding._put_meta(tx, onboarding.UNITS_CONFIRMED, value)
        row = db.query_one(
            "SELECT value, updated_at FROM meta WHERE key = ?", (onboarding.UNITS_CONFIRMED,)
        )
        assert row is not None and row["value"] == value
        assert abs(utcnow() - parse_iso(row["updated_at"])) < timedelta(minutes=1), row[
            "updated_at"
        ]  # a timestamp, and now
