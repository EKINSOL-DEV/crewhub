"""Per-user "seen up to" marker for the activity feed (CL-25): monotonic, capped at the tail."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database


def get_seen(db: Database, user_id: str) -> int:
    with db.lock:
        row = db.conn.execute(
            "SELECT activity_seen_seq FROM users WHERE principal_id = ?", (user_id,)
        ).fetchone()
    return int(row["activity_seen_seq"]) if row is not None else 0


def mark_seen(db: Database, user_id: str, seq: int) -> int:
    """Raise the marker to `seq` (an older value changes nothing); return the stored value."""
    with db.write() as conn:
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
            conn.execute(
                "UPDATE users SET activity_seen_seq = ? WHERE principal_id = ?", (stored, user_id)
            )
        return stored
