"""Check what the live event stream tells a person about a particular comment."""

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.db.connection import Database


def told_on_catching_up(db: Database, ticket_id: str, viewer: str) -> list[str]:
    """The events that tell a viewer of a mention who reads the whole ticket's events at once."""
    flt = EventFilter(viewer_id=viewer, notify_for=viewer, ticket_id=ticket_id)
    events, _ = fetch_events(db, after=0, limit=100, flt=flt)
    return [event["type"] for event in events if event.get("notify") == "mention"]


def told_by_an_edit(db: Database, ticket_id: str, viewer: str) -> list[bool]:
    """Per edit of a comment on the ticket, oldest first: does the viewer hear of a mention?"""
    flt = EventFilter(
        viewer_id=viewer, notify_for=viewer, ticket_id=ticket_id, types=("comment.updated",)
    )
    events, _ = fetch_events(db, after=0, limit=20, flt=flt)
    return [event.get("notify") == "mention" for event in events]


def has_mention(db: Database, comment_id: str, viewer: str) -> bool:
    row = db.query_one("SELECT ticket_id FROM comments WHERE id = ?", (comment_id,))
    assert row is not None
    flt = EventFilter(
        viewer_id=viewer, notify_for=viewer, ticket_id=row["ticket_id"], types=("comment.created",)
    )
    events, _ = fetch_events(db, after=0, limit=20, flt=flt)
    (event,) = [e for e in events if e["payload"]["commentId"] == comment_id]
    return event.get("notify") == "mention"
