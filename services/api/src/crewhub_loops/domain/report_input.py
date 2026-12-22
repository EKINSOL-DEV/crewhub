"""One optional, bounded input for comparing committed automatic release reports.

Only the transaction owner holds the original publication and saved row. After commit
the queue gets display fields and the exact variant that survived the savepoint.
Nothing here opens a connection, runs plugin code or starts a worker.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from queue import Empty, Full, Queue, ShutDown
from typing import TYPE_CHECKING, Literal
from weakref import ref

from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.db.connection import Database
    from crewhub_loops.domain.reports import WrittenReport

CAPACITY = 16
type LossReason = Literal["queue_full", "stopped_early", "worker_failed"]
type Loss = tuple[str, LossReason, str]


@dataclass(frozen=True, slots=True, repr=False)
class ReportSample:
    project_id: str  # only for checking enablement
    label: str
    day: str
    count: int
    members: tuple[tuple[str, str], ...]
    keys_only: bool
    saved: tuple[str, str, str, str]  # title, summary, body_json, body_text


type Batch = tuple[list[ReportSample], Counter[Loss]]


class ReportInput:
    """One database and one observer lifetime. A loss invalidates that run."""

    def __init__(self, db: Database) -> None:
        self._source = ref(db)
        self._items = Queue[ReportSample](maxsize=CAPACITY)
        self._lock = threading.Lock()
        self._lost: Counter[str] = Counter()
        self._pending: Counter[Loss] = Counter()
        self._claimed = False
        self._sampled = False
        self._active = 0
        self._expected = 0
        self._cutoff: float | None = None

    def seal(self, deadline: float) -> bool:
        """End admission now. Keep the queue writable until all earlier offers return."""
        with self._lock:
            self._cutoff = deadline if self._cutoff is None else min(self._cutoff, deadline)
            if self._active:
                return False
            self.close()
            return True

    @property
    def deadline(self) -> float:
        with self._lock:
            return float("inf") if self._cutoff is None else self._cutoff

    @property
    def expected(self) -> int:
        """Stable after sealing, including samples lost before the consumer could see them."""
        with self._lock:
            return self._expected

    def close(self) -> None:
        """Stop accepting offers, leaving committed samples available to drain."""
        # Queue.shutdown and put_nowait serialize admission under the same mutex.
        self._items.shutdown()

    def take(self) -> ReportSample | None:
        """A manual read and an evidence consumer must never share a queue."""
        with self._lock:
            if self._claimed:
                raise RuntimeError("Report input already claimed")
            item = self._take()
            if item is not None:
                self._sampled = True
            return item

    def _take(self) -> ReportSample | None:
        try:
            item = self._items.get_nowait()
        except (Empty, ShutDown):
            return None
        self._items.task_done()
        return item

    @contextmanager
    def claim(self, db: Database) -> Iterator[Callable[[], Batch]]:
        """Reserve this input while opening the boot. A failed start consumes nothing."""
        with self._lock:
            if self._claimed or self._sampled or self._source() is not db:
                raise RuntimeError("Report input unavailable")
            self._claimed = True
        try:
            yield self._batch
        except BaseException:
            with self._lock:
                self._claimed = False
            raise

    def _batch(self) -> Batch:
        # Never hold this lock over a read, a plugin call or a write to the database.
        with self._lock:
            samples = []
            for _ in range(CAPACITY):
                item = self._take()
                if item is None:
                    break
                samples.append(item)
            pending, self._pending = self._pending, Counter()
            return samples, pending

    def _lose(self, kind: str, reason: LossReason) -> None:
        try:
            day = now_iso()[:10]
        except Exception:  # noqa: BLE001 - a clock failure cannot escape an after-commit offer
            day = ""
        with self._lock:
            self._lost[kind] += 1
            key: Loss = (kind, reason, day)
            # Even a permanently stalled consumer cannot retain unbounded daily buckets.
            if key not in self._pending and len(self._pending) >= CAPACITY:
                key = (kind, reason, "")  # date overflow at the next flush
            self._pending[key] += 1

    def losses(self) -> dict[str, int]:
        with self._lock:
            return dict(self._lost)


class Pending:
    """At most one saved report per publish or retry. Only write_tx calls this on commit."""

    def __init__(self, db: Database, target: ReportInput) -> None:
        self._db = db
        self._target = target
        self.written: WrittenReport | None = None

    def capture(self, written: WrittenReport | None) -> None:
        """Register a saved variant inside the transaction, before the callback can be lost.

        A rollback and a missing callback can look alike to the observer. An unmatched
        reservation disqualifies the run, without ever offering uncommitted data.
        """
        if written is not None:
            with self._target._lock:
                self._target._expected += 1
            self.written = written

    def __call__(self) -> None:
        written, self.written = self.written, None
        if written is None:
            return
        facts, row, keys_only = written
        target = self._target
        # A full queue or a failed copy costs one comparison. No details leave the writer.
        kind = "keys_only" if keys_only else "full"
        reason: LossReason = "worker_failed"  # includes an offer from another database
        try:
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
        except Full:
            reason = "queue_full"
        except ShutDown:
            reason = "stopped_early"
        except Exception:  # noqa: BLE001 - a copy failure is counted without the report text
            reason = "worker_failed"
        # A detached queue accounts for its own loss. Never send the old data to its successor.
        target._lose(kind, reason)


@contextmanager
def pending(db: Database, target: ReportInput | None) -> Iterator[Pending | None]:
    """Cover the full write, including its after-commit callback or a rollback without one."""
    if target is None:
        yield None
        return
    with target._lock:
        offer = Pending(db, target) if target._cutoff is None else None
        if offer is not None:
            target._active += 1
    try:
        yield offer
    finally:
        if offer is not None:
            offer.written = None  # a dropped transaction never ran the callback
            with target._lock:
                target._active -= 1
