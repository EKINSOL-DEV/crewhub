"""CL-852 (S5): the declarations of the events a feature may subscribe to, built from the server's
CLOSED lists (`contracts/events.py`), never typed again: a new event type or a changed visibility
reaches the hook registry by itself, and a test holds the two equal. Nothing here imports the
hooks package: the declarations are plain tuples the plugin loader's helper hands to it."""

from crewhub_loops.contracts.events import ADMIN_EVENT_TYPES, EVENT_TYPES, FEED_TYPES


def event_declarations() -> tuple[tuple[str, bool, bool], ...]:
    """(type, admin only, in the activity feed) for every event type, in the list's order."""
    admin = frozenset(ADMIN_EVENT_TYPES)
    return tuple((t, t in admin, t in FEED_TYPES) for t in EVENT_TYPES)
