"""Per-user "seen up to" marker for the activity feed (CL-25): monotonic, capped at the tail."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row


def get_seen(db: Database, user_id: str) -> int:
    row = db.query_one("SELECT activity_seen_seq FROM users WHERE principal_id = ?", (user_id,))
    return int(row["activity_seen_seq"]) if row is not None else 0


def _store_seen(tx: Tx, user_id: str, seq: int) -> None:
    with authorize(tx, (), one_row("users", UPDATE, user_id, "activity_seen_seq"), own_state=True):
        tx.execute("UPDATE users SET activity_seen_seq = ? WHERE principal_id = ?", (seq, user_id))


def mark_seen(db: Database, user_id: str, seq: int) -> int:
    """Raise the marker to `seq` (an older value changes nothing); return the stored value."""
    with write_tx(db) as tx:
        conn = tx.conn
        row = conn.execute(
            "SELECT activity_seen_seq FROM users WHERE principal_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            raise ApiError("not_found", "User not found")
        tail = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0])
        if seq > tail:
            raise ApiError("validation_error", "seq is beyond the latest event")
        stored = max(int(row["activity_seen_seq"]), seq)
        if stored != row["activity_seen_seq"]:
            _store_seen(tx, user_id, stored)
        return stored
