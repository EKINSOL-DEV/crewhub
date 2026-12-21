"""Check what the live event stream tells a person about a particular comment."""

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.db.connection import Database


def has_mention(db: Database, comment_id: str, viewer: str) -> bool:
    row = db.query_one("SELECT ticket_id FROM comments WHERE id = ?", (comment_id,))
    assert row is not None
    flt = EventFilter(
        viewer_id=viewer, notify_for=viewer, ticket_id=row["ticket_id"], types=("comment.created",)
    )
    events, _ = fetch_events(db, after=0, limit=20, flt=flt)
    (event,) = [e for e in events if e["payload"]["commentId"] == comment_id]
    return event.get("notify") == "mention"
