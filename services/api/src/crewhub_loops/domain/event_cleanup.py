"""CL-965: old events of the lane watch are removed. Nothing else of the event log ever is.

THE RULE: an event stays for ever unless its type stands in `MAY_GO`, with how long it is kept.
Activity, the notices, automations, releases, milestones, the tutorial and the standing of an agent
are all read back from old events. A type may stand in `MAY_GO` only when nothing reads it back
after it was sent. `lane-watch.updated` is such a type: it only says "the lanes changed, ask again",
and who asks reads the lanes and not the event. tests/test_event_cleanup.py holds the rule: it fails
as soon as other code names a type that may go.

Three things stay besides, whatever their type: the newest event (its number is the end of the log,
which the stream and the pages ask for), an event of a project or a ticket, and an event that a
notice points at.

The work goes in small steps on the beat of `api/main.py` (every three seconds): one short write of
at most `STEP` rows, then everybody else has a turn. When nothing is left it looks again an hour
later. SQLite keeps the emptied pages in the file and fills them again: the file stops growing, it
does not get smaller."""

import time
from collections.abc import Callable, Mapping
from types import MappingProxyType

from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import iso_after

DAY = 86_400
MAY_GO: Mapping[str, int] = MappingProxyType(
    {"lane-watch.updated": 7 * DAY}
)  # how many seconds each is kept
STEP = 500
IDLE_S = 3600.0

# The oldest `STEP` first, and only then their age: a step never walks over the rows that stay.
_OLDEST = (
    "SELECT seq FROM (SELECT e.seq, e.ts FROM events e WHERE e.type = ?"
    " AND e.seq < (SELECT max(seq) FROM events)"
    " AND e.project_id IS NULL AND e.ticket_id IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.event_seq = e.seq)"
    " ORDER BY e.seq LIMIT ?) WHERE ts < ?"
)


def step(db: Database, event_type: str) -> int:
    """Removes at most `STEP` old events of one type that may go; returns how many."""
    old = (event_type, STEP, iso_after(-MAY_GO[event_type]))
    if db.query_one(f"{_OLDEST} LIMIT 1", old) is None:  # nothing to do: no write is opened
        return 0
    with db.write() as conn:
        return conn.execute(f"DELETE FROM events WHERE seq IN ({_OLDEST})", old).rowcount  # noqa: S608


class EventCleanup:
    def __init__(self, db: Database, clock: Callable[[], float] = time.monotonic) -> None:
        self._db, self._clock, self._next = db, clock, 0.0

    def tick(self) -> None:
        """One step for each type; an hour of rest when none of them had a full step."""
        now = self._clock()
        if now < self._next:
            return
        self._next = now + IDLE_S  # also after a failure
        if any([step(self._db, event_type) == STEP for event_type in MAY_GO]):
            self._next = 0.0
