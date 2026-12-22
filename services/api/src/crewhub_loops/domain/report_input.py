"""One optional, bounded input for comparing committed automatic release reports.

Only the transaction owner holds the original publication and saved row. After commit
the queue gets display fields and the exact variant that survived the savepoint.
Nothing here opens a connection, runs plugin code or starts a worker.
"""

from __future__ import annotations

import threading
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from queue import Empty, Queue, ShutDown
from typing import TYPE_CHECKING
from weakref import ref

if TYPE_CHECKING:
    from crewhub_loops.db.connection import Database
    from crewhub_loops.domain.reports import WrittenReport

CAPACITY = 16


@dataclass(frozen=True, slots=True, repr=False)
class ReportSample:
    project_id: str  # only for checking enablement
    label: str
    day: str
    count: int
    members: tuple[tuple[str, str], ...]
    keys_only: bool
    saved: tuple[str, str, str, str]  # title, summary, body_json, body_text


class ReportInput:
    """One database and one observer lifetime. A loss invalidates that run."""

    def __init__(self, db: Database) -> None:
        self._source = ref(db)
        self._items = Queue[ReportSample](maxsize=CAPACITY)
        self._lock = threading.Lock()
        self._lost: Counter[str] = Counter()

    def close(self) -> None:
        """Stop accepting offers, leaving committed samples available to drain."""
        # Queue.shutdown and put_nowait serialize admission under the same mutex.
        self._items.shutdown()

    def take(self) -> ReportSample | None:
        try:
            item = self._items.get_nowait()
        except (Empty, ShutDown):
            return None
        self._items.task_done()
        return item

    def losses(self) -> dict[str, int]:
        with self._lock:
            return dict(self._lost)


class Pending:
    """At most one saved report per publish or retry. Only write_tx calls this on commit."""

    def __init__(self, db: Database, target: ReportInput) -> None:
        self._db = db
        self._target = target
        self.written: WrittenReport | None = None

    def __call__(self) -> None:
        written, self.written = self.written, None
        if written is None:
            return
        facts, row, keys_only = written
        target = self._target
        # A full queue or a failed copy costs one comparison. No details leave the writer.
        with suppress(Exception):
            if target._source() is self._db:
                # Core refused the full text for a keys-only report. Keep its exact
                # key order and never carry those titles into the comparison.
                members = facts.members
                if keys_only:
                    members = tuple((key, "") for key, _title in members)
                sample = ReportSample(
                    project_id=facts.project_id,
                    label=facts.label,
                    day=facts.day,
                    count=facts.count,
                    members=members,
                    keys_only=keys_only,
                    saved=(row["title"], row["summary"], row["body_json"], row["body_text"]),
                )
                target._items.put_nowait(sample)
                return
        # A detached queue accounts for its own loss. Never send the old data to its successor.
        with target._lock:
            target._lost["keys_only" if keys_only else "full"] += 1


def pending(db: Database, target: ReportInput | None) -> Pending | None:
    return None if target is None else Pending(db, target)
