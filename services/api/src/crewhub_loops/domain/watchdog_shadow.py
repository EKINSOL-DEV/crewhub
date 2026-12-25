"""CL-859 W3e: the shadow of the `watchdog-nudge` built-in, off by default.

The idea (plan CL-859 §4.1): at a decision point core builds its facts, answers, and ACTS, exactly
as before. A shadow then asks the built-in the same question on the same frozen facts, compares the
two answers byte for byte, and counts the outcome. The built-in's answer is never used. This module
is the whole mechanism, so that the slice that wires it (W3e-2) only has to hand it
`(hook, kind, facts, core's answer)`.

* A `Shadow` is SINGLE-USE: one `start`, one `stop`. Everything the worker touches (the queue, the
  counts waiting to be written, the boot) belongs to that one object, so a worker that outlives its
  `stop` can never meet a later shadow's state.
* `Shadow.submit(items)`, the tick's side: it takes the shadow's small lock (never held across I/O)
  and does nothing else. It never waits for SQLite, never reads the database and never runs the
  built-in. Each item is snapshotted (`freeze_item`: dicts, lists and sets become read-only forms,
  an object that cannot be frozen is refused and counted), so a caller that reuses its dict
  afterwards cannot change the question. A full queue drops the list and counts it.
* ONE worker thread (daemon) takes a list, asks `evaluate(item)` for each item (in W3e-2 that is
  `Session.run_targeted`; here it is injected), compares, and writes the batch's evidence through
  the ordinary `write_tx`. Per list a TIME BUDGET (`BUDGET_S`, 200 ms), checked BEFORE each call:
  the items it did not reach are counted `skipped` and the batch is tainted (`budget`). The budget
  is cooperative: a thread cannot be interrupted, so one call that hangs is not stopped. A call
  slower than `SLOW_S` (50 ms) is flagged `slow`.
* Memory is bounded whatever happens: what waits to be written is a count per (hook, kind, day)
  with at most `PENDING_MAX` entries (more share one bucket and taint the boot) and at most
  `TAINTS_MAX` (reason, day) taints. The queue holds `queue_max` lists of at most `ITEMS_MAX`
  ordinary questions plus one per grouping kind. A boot that lost anything is never marked clean.
* The WORKER writes, and only it (the caller of `stop` never touches the database). It waits for the
  PROCESS lock of the database at most `BUSY_WAIT_S` and holds nothing itself meanwhile (a stop, or
  a queue that fills up, ends that wait sooner): if it is still busy then, the batch is lost and
  tainted (`write_busy`). The SQLite write lock is another matter: `write_tx` waits for it as every
  writer of this server does (the busy timeout, and `Database.write`'s two further tries), and the
  worker holds the process lock meanwhile. So `submit` and `stop` never wait for SQLite, but an
  ORDINARY user of the database (the watchdog's own tick, `Database.close`) needs that same process
  lock and can wait behind a worker that is inside SQLite's wait: the wait every writer has, not
  one the shadow adds to the tick's own work. A failed write is a taint (`write_failed`), kept in
  memory and written with the next batch.
* `stop(join_s)` has ONE monotonic deadline, taken at entry: the lock, the join and the abandonment
  spend one allowance. The caller drains and writes nothing: the worker asks the lists still
  queued, writes once, and marks the boot's clean stop only if nothing was lost on this boot. A
  worker that has not ended by the deadline is abandoned: counted (`worker_hung`; the lists still
  queued and the unasked rest of the batch in hand are reported `skipped`). The abandonment is
  checked INSIDE the final write, after SQLite's lock is held: an abandoned worker's write is
  rolled back whole, so the database never says clean where the report says tainted.
* Lifecycle is ONE state under the shadow's lock (new, starting, running, closing, closed): a stop
  that comes first, even while `start` runs, closes admission for good.
* Outcomes: `equal`, `differ`, `missing` (the built-in is absent, off or unavailable: never "no
  difference"), `error` (it raised, or its answer is malformed), `skipped` (not asked: budget, a
  full queue, a refused item, a stop).
* The kill switch is `Settings.watchdog_shadow`, read ONCE by whoever creates the shadow.

What is stored: counts by (feature, hook, kind, outcome, day, boot), and for a `differ` or slow
result a case with the sha256 of the two canonical answers (a `missing` or `error` is counted, with
no case). Never a ticket key, a name or a text. `observe` combines the persisted comparison window
with the state of this process's worker. It covers submitted work only, starting at admission."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol, runtime_checkable

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.ask_times import AskTimes
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.shadow_evidence import Outcome, Result, TaintReason

log = logging.getLogger(__name__)

FEATURE: Final = "watchdog-nudge"
QUEUE_MAX = 50  # tick lists waiting for the worker; a full queue drops a list and counts it
BUDGET_S = 0.2  # the time the worker spends asking the built-in for ONE list of a tick
SLOW_S = 0.05  # a call slower than this is flagged
STOP_JOIN_S = 2.0  # the ONE deadline of a stop
PENDING_MAX = 64  # distinct (hook, kind, day) counts waiting to be written; more share one bucket
TAINTS_MAX = 16  # distinct (reason, day) taints waiting to be written
BUSY_WAIT_S = 0.5  # the worker waits this long for the database, per write and in all of a stop
BUSY_LOOK_S = 0.002  # and looks this often whether it still may: a queue fills up fast
IDLE_POLL_S = 0.25  # an idle worker looks at the abandonment flag this often
LATE_WRITE_WAIT_S = 0.05  # a loss after the last flush waits this long for the database, no more
ITEMS_MAX = 200  # ordinary questions per tick, independent of the grouping comparisons
SAID_MAX = 64  # distinct log lines per process


@dataclass(frozen=True)
class Item:
    """One question: the hook asked, a kind word, the frozen facts (what the hook is called with,
    by name), and core's own answer to the same facts."""

    hook: str
    kind: str
    facts: Mapping[str, Any]
    core: object
    project_id: str | None = None  # a project hook is asked for ONE project (its enablement)
    # applied to the built-in's answer before the comparison: a word that has no counterpart in
    # core's answer (a `Decline.reason`) is dropped here, never ignored by the comparison itself
    norm: Callable[[object], object] | None = None


VIEWS = "crewhub_loops.hooks."  # the only dataclasses a snapshot accepts: the hooks' own views
DEPTH_MAX = 12


class Refused(ValueError):  # noqa: N818 - a counted refusal, never an error of the tick
    """The item cannot be snapshotted."""


@lru_cache(maxsize=32)
def _view_fields(cls: type[Any]) -> tuple[str, ...]:
    """Cache only field names. Every instance still needs its own checks."""
    return tuple(f.name for f in dataclasses.fields(cls))


def _check_retained(value: object, depth: int, active: frozenset[int]) -> None:
    """A retained view must already be immutable all the way down. A dict compares equal
    to its proxy and a set to its frozen copy, even when the caller can still change them."""
    if value is None or type(value) in (str, int, float, bool):
        return
    if depth >= DEPTH_MAX or id(value) in active:
        raise Refused("cycle or depth")
    deeper, inner = depth + 1, active | {id(value)}
    if type(value) is tuple or type(value) is frozenset:
        for member in value:
            _check_retained(member, deeper, inner)
        return
    _check_view(value, deeper, inner)


def _check_view(value: object, deeper: int, inner: frozenset[int]) -> None:
    cls: type[Any] = type(value)
    if not (
        dataclasses.is_dataclass(cls)
        and cls.__module__.startswith(VIEWS)
        and cls.__dataclass_params__.frozen  # type: ignore[attr-defined]
    ):
        raise Refused(cls.__name__)
    for name in _view_fields(cls):
        field = getattr(value, name)
        if field is None or type(field) in (str, int, bool):
            continue
        if type(field) is float and field != field:  # NaN failed the original field equality check
            raise Refused(name)
        _check_retained(field, deeper, inner)


def freeze(value: object, depth: int = 0, active: frozenset[int] = frozenset()) -> object:
    """A read-only snapshot of PLAIN values and the hooks' own view types, or `Refused`. A dict
    becomes a mapping proxy of a copy (its keys must be strings), a list a tuple, a set a frozenset;
    scalars stay. A frozen hook view is kept intact only if every field is already immutable,
    including any tuple members and nested views. No constructor runs here. A cycle, too much
    depth, non-string keys and anything else are refused."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth >= DEPTH_MAX or id(value) in active:
        raise Refused("cycle or depth")
    deeper, inner = depth + 1, active | {id(value)}
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise Refused("keys")
        return MappingProxyType({k: freeze(v, deeper, inner) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v, deeper, inner) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v, deeper, inner) for v in value)
    _check_view(value, deeper, inner)
    return value


def freeze_item(item: Item) -> Item:
    """The item with its facts and core's answer snapshotted (`Refused` when it cannot be)."""
    facts = freeze(item.facts)
    if not isinstance(facts, Mapping):
        raise Refused("facts")
    # every OTHER field (project_id, norm, any later one) rides along: `replace`, not a rebuild
    return dataclasses.replace(item, facts=facts, core=freeze(item.core))


def canonical(value: object) -> bytes:
    """The answer as canonical JSON: dataclasses as objects tagged with their class, tuples and
    lists as lists, keys
    sorted, no spaces. An unknown type raises TypeError (the caller counts `error`)."""

    def plain(v: object) -> object:
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            fields = {f.name: plain(getattr(v, f.name)) for f in dataclasses.fields(v)}
            return {"__type__": type(v).__name__, **fields}
        if isinstance(v, (list, tuple)):
            return [plain(x) for x in v]
        if isinstance(v, (str, int, float, bool)) or v is None:
            return v
        raise TypeError(type(v).__name__)

    return json.dumps(
        plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode()


def digest(core: object, plugin: object) -> str:
    """sha256 of the two canonical answers, the plugin's after the core's, separated by a zero
    byte."""
    return _digest_bytes(canonical(core), canonical(plugin))


def _digest_bytes(core: bytes, plugin: bytes) -> str:
    h = hashlib.sha256()
    h.update(core)
    h.update(b"\0")
    h.update(plugin)
    return h.hexdigest()


def compare(
    core: object, answer: Any, norm: Callable[[object], object] | None = None
) -> tuple[Outcome, str]:
    """(outcome, digest) of one question. Never raises."""
    try:
        status = getattr(answer, "status", None)
        if status == "missing":
            return "missing", ""
        if status != "ok":
            return "error", ""
        value = answer.value if norm is None else norm(answer.value)
        left, right = canonical(core), canonical(value)
        return ("equal" if left == right else "differ"), _digest_bytes(left, right)
    except Exception:  # noqa: BLE001 - an answer that cannot be compared is an error, never a difference
        return "error", ""


@dataclass(frozen=True)
class WorkerState:
    """One instant under the worker's condition. Counts contain no question data."""

    boot: int | None
    running: bool
    alive: bool
    abandoned: bool
    healthy: bool
    admissions: int
    submitting: int
    pending_items: int
    batch_items: int
    written: int
    lost: int
    taints: tuple[TaintReason, ...]

    @property
    def settled(self) -> bool:
        return (
            self.running
            and self.alive
            and self.healthy
            and not self.abandoned
            and not (self.submitting or self.pending_items or self.batch_items)
            and not (self.lost or self.taints)
        )


@runtime_checkable
class EvidenceReader(Reader, Protocol):
    """A trusted producer binds the source when it makes a fresh, independent reader.
    Use one store and one consistent snapshot or forward-only view throughout a read.
    The source is the process database object, used only for identity. Boot IDs and
    answer counts can coincide across installations and cannot establish provenance."""

    @property
    def shadow_source(self) -> Database: ...


ReadIssue = Literal[
    "inactive", "busy", "shared_reader", "foreign_reader", "read_failed", "stale", "changed"
]


@dataclass(frozen=True)
class Observation:
    """The persisted window alone cannot describe this process's pending work.
    Only the entire snapshot can be ready. It grants no permission to switch modes."""

    worker: WorkerState | None
    evidence: ev.Window | None = None
    issue: ReadIssue | None = None

    @property
    def ready(self) -> bool:
        return (
            self.issue is None
            and self.worker is not None
            and self.worker.settled
            and self.evidence is not None
            and self.evidence.ready
        )


@dataclass
class StopReport:
    """What `stop` found: fixed numbers, the shutdown's own line."""

    ran: bool = False  # the shadow was running when the stop came (False: it never started)
    worker_alive: bool = False  # the worker did not end within the deadline
    skipped: int = 0  # items never asked: still queued, or the rest of the batch in hand
    tainted: bool = False  # anything was lost or failed on this boot, the final write included


class Abandoned(Exception):  # noqa: N818 - raised inside the write to roll it back
    """`stop` gave up on the worker: whatever it was about to write is dropped."""


class Shadow:
    def __init__(
        self,
        db: Database,
        evaluate: Callable[[Item], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], str] = ev.today,
        budget_s: float = BUDGET_S,
        slow_s: float = SLOW_S,
        queue_max: int = QUEUE_MAX,
        poll_s: float = IDLE_POLL_S,
    ) -> None:
        self._poll_s = poll_s
        self._db = db
        self._evaluate = evaluate
        self._clock = clock
        self._today = today
        self._budget_s = budget_s
        self._slow_s = slow_s
        self._queue_max = queue_max
        # ONE lifecycle state, changed only under `_cond`: new -> starting -> running -> closing,
        # and `closed` from new or starting (a stop that came first, or a start that failed).
        self._cond = threading.Condition()
        self._state = "new"
        self._pending: deque[tuple[Item, ...]] = deque()  # the tick's lists, snapshotted
        self._pending_items = 0
        self._admissions = 0  # never reset, even if a whole submission finishes during a read
        self._batch_items = 0  # through the flush, including the last evaluation and its write
        self._active = 0  # items of the batch in hand that were not asked yet
        self._lost: Counter[tuple[str, str, str]] = Counter()  # (hook, kind, day) -> skipped
        self._taints: set[tuple[TaintReason, str]] = set()  # (reason, day) waiting to be written
        self._said: set[tuple[str, str, str]] = set()
        self._healthy = True  # nothing was lost or failed on this boot, for good once false
        self._clean_pending = False  # the worker is in the write that carries the clean mark
        self._inflight = 0  # submits between their admission and their hand-over
        self._final = False  # the worker's last flush took what was waiting: later losses write
        self._abandoned = threading.Event()  # stop gave up on the worker
        self._wait_until = float("inf")  # a stop sets the last moment to wait for the database
        self._boot: int | None = None
        self._thread: threading.Thread | None = None
        self.written = 0
        self.times: AskTimes | None = None  # who makes the evaluator may keep its times here

    # lifecycle: whoever creates the shadow (the app's lifespan, in W3e-2) --------------------
    def start(self) -> bool:
        """A boot row, then the worker; True when it is running. A database that refuses the boot
        row, or a thread that cannot start, leaves the shadow OFF (nothing is queued) and says
        False: the caller must not arm anything. Single-use: a second start raises. A `stop` that
        comes while this runs wins: nothing is published, admission stays closed (False)."""
        with self._cond:
            if self._state != "new":
                raise RuntimeError("a shadow is single-use: make a new one")
            self._state = "starting"
        try:
            boot = ev.start_boot(self._db)
            thread = threading.Thread(target=self._run, name="watchdog-shadow", daemon=True)
        except Exception as exc:  # noqa: BLE001 - the shadow is optional: off, one line
            self._give_up(exc)
            return False
        with self._cond:
            if self._state != "starting":
                return False  # stopped meanwhile: the boot row stays, unclean, and nothing runs
            self._boot, self._thread = boot, thread
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001 - e.g. no thread to be had
                self._thread = None
                self._state = "closed"
                log.warning("watchdog shadow: off, it did not start (%s)", type(exc).__name__)
                self._mark_unstarted(boot)
                return False
            self._state = "running"
        return True

    def _mark_unstarted(self, boot: int) -> None:
        """Best effort: the boot row of a worker that never ran is tainted, not left idle."""
        try:
            ev.record_batch(self._db, boot, [], [(FEATURE, "worker_failed", self._today())])
        except Exception:  # noqa: BLE001, S110 - the row stays unclean, which is the safe side
            pass

    def _give_up(self, exc: Exception) -> None:
        with self._cond:
            self._state = "closed"
        log.warning("watchdog shadow: off, it did not start (%s)", type(exc).__name__)

    def worker_alive(self) -> bool:
        """A worker that missed its join can still finish during plugin shutdown."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _snapshot(self) -> WorkerState | None:
        if not self._cond.acquire(blocking=False):
            return None
        try:
            reasons = {r if r in ev.TAINT_REASONS else "worker_failed" for r, _ in self._taints}
            return WorkerState(
                boot=self._boot,
                running=self._state == "running",
                alive=self.worker_alive(),
                abandoned=self._abandoned.is_set(),
                healthy=self._healthy,
                admissions=self._admissions,
                submitting=self._inflight,
                pending_items=self._pending_items,
                batch_items=self._batch_items,
                written=self.written,
                lost=sum(self._lost.values()),
                taints=tuple(r for r in ev.TAINT_REASONS if r in reasons),
            )
        finally:
            self._cond.release()

    def stop(self, join_s: float = STOP_JOIN_S) -> StopReport:
        """ONE monotonic deadline, taken at entry: taking the lock, the join and the abandonment all
        spend the same allowance. Touches no database. See the module's text."""
        begun = time.monotonic()
        deadline = begun + join_s
        # one allowance for every write still to come, so that the worker can end within ours
        self._wait_until = min(self._wait_until, begun + min(BUSY_WAIT_S, join_s / 2))
        report = StopReport()
        if not self._cond.acquire(timeout=max(0.0, join_s)):
            self._abandoned.set()  # a lock held that long: give up on everything
            report.ran = self._state in ("running", "closing")  # read without the lock: a hint
            report.worker_alive = self._thread is not None
            report.tainted = True
            return report
        try:
            if self._state in ("new", "starting"):
                self._state = "closed"
                return report
            report.ran = self._state in ("running", "closing")
            if self._state == "running":
                self._state = "closing"
            self._cond.notify_all()
            thread = self._thread
        finally:
            self._cond.release()
        if thread is None:
            return report
        thread.join(max(0.0, deadline - time.monotonic()))
        if not thread.is_alive():
            report.tainted = not self._healthy
            return report
        report.worker_alive = True
        if self._cond.acquire(timeout=max(0.0, deadline - time.monotonic())):
            try:
                if not self._clean_pending:  # the worker is not committing a clean stop
                    self._abandoned.set()
                    self._taint_locked("worker_hung")
                report.skipped = self._pending_items + self._active
            finally:
                self._cond.release()
        else:
            self._abandoned.set()
            report.tainted = True  # the lock was not ours: what the boot lost is unknown
            return report
        report.tainted = True  # an abandoned worker never leaves a clean boot
        return report

    # the tick's side ---------------------------------------------------------------------------
    def submit(self, items: Sequence[Item]) -> bool:
        """Snapshot, then a short lock; nothing else, and it never raises. False: not queued (not
        started, closed, full or refused: counted)."""
        if not items:
            return False
        with self._cond:  # ADMISSION: running (queue it) or closing (a late producer: count it)
            state = self._state
            if state == "running":
                self._admissions += 1
                self._inflight += 1  # the worker waits for a submit that is already in progress
        if state == "closing":
            self._lose(items, "stopped_early")
            return False
        if state != "running":
            return False
        try:
            return self._queue(items)
        finally:
            with self._cond:
                self._inflight -= 1
                self._cond.notify_all()

    def _queue(self, items: Sequence[Item]) -> bool:
        frozen: list[Item] = []
        refused: list[Item] = []
        ordinary = 0
        grouped: set[str] = set()
        for one in items:
            try:
                # Grouping questions can precede the Planned scan. Keep its place in the
                # original allowance without changing the order or the worker's time budget.
                if one.hook == "compose_nudge" and one.kind in ev.GROUPING_KINDS:
                    if one.kind in grouped:
                        raise Refused("duplicate grouping")
                    grouped.add(one.kind)
                else:
                    ordinary += 1
                    if ordinary > ITEMS_MAX:
                        raise Refused("too many")
                frozen.append(freeze_item(one))
            except Exception:  # noqa: BLE001 - an item that cannot be snapshotted is a counted refusal
                refused.append(one)
        full: list[Item] = []
        with self._cond:
            # still counted in `_inflight`: a stop that came meanwhile waits for this hand-over
            if self._abandoned.is_set():
                full = list(frozen)
                queued = False
            else:
                queued = bool(frozen) and len(self._pending) < self._queue_max
            if queued:
                self._pending.append(tuple(frozen))
                self._pending_items += len(frozen)
                self._cond.notify()
            else:
                full = frozen
        if refused:
            self._lose(refused, "worker_failed")
        if full:
            self._lose(full, "stopped_early" if self._abandoned.is_set() else "queue_full")
        return queued

    # state ---------------------------------------------------------------------------------------
    def _taint_locked(self, reason: TaintReason, day: str = "") -> None:
        self._healthy = False  # for good: no later write makes this boot approvable
        key = (reason, day or self._today())
        if key in self._taints or len(self._taints) < TAINTS_MAX:
            self._taints.add(key)

    def _merge_locked(self, counts: Mapping[tuple[str, str], int], day: str) -> None:
        self._healthy = False
        for (hook, kind), n in counts.items():
            key = (hook, kind, day)
            if key not in self._lost and len(self._lost) >= PENDING_MAX:
                key = ("other", "other", "")  # ONE overflow bucket (dated at its write)
                self._taint_locked("queue_full", day)
            self._lost[key] += n

    def lost(self, hook: str, kind: str) -> None:
        """A comparison the producer could not even build: counted (skipped) and the boot tainted,
        like any other loss. Never raises."""
        if self._state not in ("running", "closing"):
            return
        try:
            self._lose([Item(hook, kind, {}, None)], "worker_failed")
        except Exception:  # noqa: BLE001, S110 - the loss of a loss: nothing left to do
            pass

    def _lose(self, items: Sequence[Item], reason: TaintReason) -> None:
        """Count items skipped, today, and taint; the batch-sized work is done before the lock."""
        counts = Counter((ev.word(one.hook), ev.word(one.kind)) for one in items)
        day = self._today()
        with self._cond:
            self._merge_locked(counts, day)
            self._taint_locked(reason, day)
            late = self._final
        if late:
            self._write_late()

    def taint(self, reason: TaintReason) -> None:
        """The boot is not trustworthy for a reason only the caller knows (a producer that did not
        stop in time). Never raises."""
        try:
            with self._cond:
                self._taint_locked(reason)
                late = self._final
            if late:
                self._write_late()
        except Exception:  # noqa: BLE001, S110 - nothing left to do
            pass

    def _write_late(self) -> None:
        """A loss that came after the worker's last flush: it writes itself (best effort, a very
        short wait for the database), so the boot that stopped clean still carries the taint."""
        if not self._db.lock.acquire(timeout=LATE_WRITE_WAIT_S):
            return  # the loss stays in memory; the process is going away
        try:
            with self._cond:
                lost, self._lost = self._lost, Counter()
                taints, self._taints = self._taints, set()
                boot = self._boot
            if boot is None or not (lost or taints):
                return
            skipped = [(FEATURE, h, k, d, n) for (h, k, d), n in lost.items()]
            written = [(FEATURE, reason, day) for reason, day in taints]
            ev.record_batch(self._db, boot, [], written, skipped, stop=False)
        except Exception:  # noqa: BLE001, S110 - the database is going away
            pass
        finally:
            self._db.lock.release()

    # the worker's side -------------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            with self._cond:
                self._batch_items = 0  # the previous batch's flush has returned
                while (
                    not self._pending
                    and (self._state == "running" or self._inflight > 0)
                    and not self._abandoned.is_set()
                ):
                    self._cond.wait(
                        self._poll_s
                    )  # a bounded wait: a stop that could not take the lock still ends us
                if self._abandoned.is_set() or not self._pending:
                    break  # closing and nothing left, or given up on
                batch = self._pending.popleft()
                self._pending_items -= len(batch)
                self._batch_items = len(batch)
                self._active = len(batch)
            try:
                results = self._ask(batch)
            except BaseException:  # noqa: BLE001 - the worker never dies on a bug of its own
                self._lose(batch, "worker_failed")
                results = []
            self._active = 0
            self._flush(results)
        self._flush([], final=True)

    def _ask(self, batch: Sequence[Item]) -> list[Result]:
        started = self._clock()
        out: list[Result] = []
        for n, item in enumerate(batch):
            if self._abandoned.is_set():
                break
            if self._clock() - started >= self._budget_s:
                self._lose(batch[n:], "budget")
                break
            self._active = len(batch) - n - 1
            day = self._today()  # the day the comparison STARTS
            t0 = self._clock()
            try:
                answer = self._evaluate(item)
                outcome, dig = compare(item.core, answer, item.norm)
            except Exception:  # noqa: BLE001 - a built-in that raises is an `error`, never an exception here
                outcome, dig = "error", ""
            if outcome in ("missing", "error"):  # counted, and the boot is not a clean one
                with self._cond:
                    self._taint_locked("worker_failed", day)
            slow = self._clock() - t0 > self._slow_s
            out.append(Result(FEATURE, item.hook, item.kind, outcome, dig, slow, day))
            self._say(item, outcome)
        return out

    def _say(self, item: Item, outcome: str) -> None:
        """ONE log line per (hook, kind, outcome) per process, non-equal only, at most SAID_MAX."""
        if outcome == "equal":
            return
        key = (ev.word(item.hook), ev.word(item.kind), outcome)
        with self._cond:
            if key in self._said or len(self._said) >= SAID_MAX:
                return
            self._said.add(key)
        log.warning("watchdog shadow: %s %s %s", *key)

    def _inside(self, final: bool) -> bool:
        """Asked INSIDE the write, once SQLite's lock is held: has stop given up on us (then the
        whole write is dropped), and does this write carry the clean mark (only the final one, only
        on a boot that stayed healthy)?"""
        with self._cond:
            if self._abandoned.is_set():
                raise Abandoned
            mark = final and self._healthy
            self._clean_pending = mark
            return mark

    def _flush(self, results: list[Result], *, final: bool = False) -> None:
        """ONE ordinary write transaction for the results and everything waiting. Never retried: a
        process lock not free in time (`_take_database`), or a failed write, loses the batch and
        taints."""
        with self._cond:
            if self._abandoned.is_set() or self._boot is None:
                return
            lost, self._lost = self._lost, Counter()
            taints, self._taints = self._taints, set()
            boot = self._boot
            will_mark = final and self._healthy
            if final:
                self._final = True  # from here a later loss writes itself
        if not (results or lost or taints or will_mark):
            return
        skipped = [(FEATURE, h, k, d, n) for (h, k, d), n in lost.items()]
        written = [(FEATURE, reason, day) for reason, day in taints]
        if not self._take_database():
            self._requeue(lost, taints, "write_busy")
            return
        try:
            ev.record_batch(
                self._db, boot, results, written, skipped, stop=lambda: self._inside(final)
            )
            self.written += len(results)
        except Abandoned:
            pass  # rolled back whole: stop reported this worker as hung
        except Exception as exc:  # noqa: BLE001 - a failed write is a taint
            self._requeue(lost, taints, "write_failed")
            log.warning("watchdog shadow: a write failed (%s)", type(exc).__name__)
        finally:
            self._db.lock.release()

    def _take_database(self) -> bool:
        """The process lock, within `BUSY_WAIT_S`. The worker holds no lock while it waits, so
        nobody waits for it. It gives up sooner when a stop asks that, and when the queue is half
        full: a question that finds no place there would not be asked at all."""
        until = time.monotonic() + BUSY_WAIT_S
        while True:
            left = min(until, self._wait_until) - time.monotonic()
            if self._abandoned.is_set() or len(self._pending) * 2 >= self._queue_max:
                left = 0.0
            if self._db.lock.acquire(timeout=max(0.0, min(left, BUSY_LOOK_S))):
                return True
            if left <= 0:
                return False

    def _requeue(
        self,
        lost: Counter[tuple[str, str, str]],
        taints: set[tuple[TaintReason, str]],
        reason: TaintReason,
    ) -> None:
        """What was waiting stays waiting (merged, bounded); the lost write is a taint (its own
        results are gone)."""
        with self._cond:
            self._clean_pending = False
            for (hook, kind, day), n in lost.items():
                self._merge_locked({(hook, kind): n}, day)
            for taint in taints:
                self._taint_locked(*taint)
            self._taint_locked(reason)


def observe(shadow: Shadow | None, reader: Reader) -> Observation:
    """Only an EvidenceReader tied to this process's store can report readiness.
    A long read on the worker's own connection can still make its write lose a batch.
    Sample on both sides of the read, without holding the worker's lock across any query.
    The admission count catches a whole batch that came and went in between."""
    if shadow is None:
        return Observation(None, issue="inactive")
    before = None
    try:
        if shadow._db.lock_held() or getattr(reader, "lock", None) is shadow._db.lock:
            return Observation(None, issue="shared_reader")
        if not isinstance(reader, EvidenceReader) or reader.shadow_source is not shadow._db:
            return Observation(None, issue="foreign_reader")
        before = shadow._snapshot()
        if before is None:
            return Observation(None, issue="busy")
        if before.boot is None or not before.running:
            return Observation(before, issue="inactive")
        evidence = ev.observed_window(reader, before.boot, before.written)
        if reader.shadow_source is not shadow._db:
            return Observation(None, issue="foreign_reader")
        after = shadow._snapshot()
    except Exception:  # noqa: BLE001 - a read failure blocks, without disclosing any data
        return Observation(before, issue="read_failed")
    if after != before:
        return Observation(after, issue="changed")
    if evidence is None:
        return Observation(after, issue="stale")
    return Observation(after, evidence)
