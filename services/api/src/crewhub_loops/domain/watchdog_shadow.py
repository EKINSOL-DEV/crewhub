"""CL-859 W3e-1: the SHADOW of the `watchdog-nudge` built-in, DORMANT: no call site, nothing
starts it.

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
* Memory is bounded whatever happens: what is waiting to be written is a count per (hook, kind,
  day) with at most `KEYS_MAX` keys (more fall into `other`) and a set of (reason, day) taints;
  never one entry per dropped item. The queue holds at most `queue_max` lists.
* The WORKER writes, and only it (the caller of `stop` never touches the database). It takes the
  PROCESS lock of the database without waiting: if that is busy, the batch is lost and tainted
  (`write_busy`). The SQLite write lock is another matter: `write_tx` waits for it as every
  writer of this server does (the busy timeout, and `Database.write`'s two further tries), and the
  worker holds the process lock meanwhile. That wait hits only the worker, never a tick and never
  `stop`.
  A failed write is a taint (`write_failed`), kept in memory and written with the next batch.
* `stop(join_s)` has ONE deadline: it closes admission, wakes the worker and joins it for `join_s`
  at most. The caller drains and writes nothing: the worker asks the lists still queued, writes
  once, and marks the boot's clean stop only if nothing was lost on this boot (no skip, no taint,
  the last write went through). A worker that has not ended by the deadline is abandoned: counted
  (`worker_hung`, the lists still queued are reported `skipped`), it writes nothing if it ever
  wakes, and the report says so. `Database.close` takes the same process lock, so it can wait for
  a worker that is inside a SQLite wait.
* Outcomes: `equal`, `differ`, `missing` (the built-in is absent, off or unavailable: never "no
  difference"), `error` (it raised, or its answer is malformed), `skipped` (not asked: budget, a
  full queue, a refused item, a stop).
* The kill switch is `Settings.watchdog_shadow`, read ONCE by whoever creates the shadow.

What is stored: counts by (feature, hook, kind, outcome, day, boot), and for a `differ` or slow
result a case with the sha256 of the two canonical answers (a `missing` or `error` is counted, with
no case). Never a ticket key, a name or a text. The reader of this evidence comes with W3e-2's
window."""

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
from types import MappingProxyType
from typing import Any, Final

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.shadow_evidence import Outcome, Result, TaintReason

log = logging.getLogger(__name__)

FEATURE: Final = "watchdog-nudge"
QUEUE_MAX = 50  # tick lists waiting for the worker; a full queue drops a list and counts it
BUDGET_S = 0.2  # the time the worker spends asking the built-in for ONE list of a tick
SLOW_S = 0.05  # a call slower than this is flagged
STOP_JOIN_S = 2.0  # the ONE deadline of a stop
KEYS_MAX = 64  # distinct (hook, kind) keys waiting to be written; more fall into `other`
SAID_MAX = 64  # distinct log lines per process


@dataclass(frozen=True)
class Item:
    """One question: the hook asked, a kind word, the frozen facts (what the hook is called with,
    by name), and core's own answer to the same facts."""

    hook: str
    kind: str
    facts: Mapping[str, Any]
    core: object


def freeze(value: object) -> object:
    """A read-only snapshot: a dict becomes a mapping proxy of a copy, a list a tuple, a set a
    frozenset, a frozen dataclass a copy with frozen fields; scalars stay. Anything else (an
    object that can still change) raises TypeError."""
    if value is None or isinstance(value, (str, int, float, bool, bytes)):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v) for v in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if not value.__dataclass_params__.frozen:  # type: ignore[attr-defined]
            raise TypeError(type(value).__name__)
        changes = {f.name: freeze(getattr(value, f.name)) for f in dataclasses.fields(value)}
        return dataclasses.replace(value, **changes)
    raise TypeError(type(value).__name__)


def freeze_item(item: Item) -> Item:
    """The item with its facts and core's answer snapshotted (TypeError when it cannot be)."""
    facts = freeze(item.facts)
    assert isinstance(facts, Mapping)
    return Item(item.hook, item.kind, facts, freeze(item.core))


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
    h = hashlib.sha256()
    h.update(canonical(core))
    h.update(b"\0")
    h.update(canonical(plugin))
    return h.hexdigest()


def compare(core: object, answer: Any) -> tuple[Outcome, str]:
    """(outcome, digest) of one question. Never raises."""
    status = getattr(answer, "status", None)
    if status == "missing":
        return "missing", ""
    if status != "ok":
        return "error", ""
    try:
        same = canonical(core) == canonical(answer.value)
        return ("equal" if same else "differ"), digest(core, answer.value)
    except Exception:  # noqa: BLE001 - an answer that cannot be compared is an error, never a difference
        return "error", ""


@dataclass
class StopReport:
    """What `stop` found: fixed numbers, the shutdown's own line."""

    worker_alive: bool = False  # the worker did not end within the deadline
    skipped: int = 0  # items still queued at the stop: not asked
    tainted: bool = False  # anything was lost or failed on this boot, the final write included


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
    ) -> None:
        self._db = db
        self._evaluate = evaluate
        self._clock = clock
        self._today = today
        self._budget_s = budget_s
        self._slow_s = slow_s
        self._queue_max = queue_max
        self._cond = threading.Condition()  # guards everything below
        self._pending: deque[tuple[str, tuple[Item, ...]]] = deque()  # (day, the tick's items)
        self._lost: Counter[tuple[str, str, str]] = Counter()  # (hook, kind, day) -> skipped
        self._taints: set[tuple[TaintReason, str]] = set()  # (reason, day) waiting to be written
        self._keys: set[tuple[str, str]] = set()
        self._said: set[tuple[str, str, str]] = set()
        self._started = False
        self._accepting = False
        self._closing = False
        self._abandoned = False  # stop gave up on the worker: it must write nothing
        self._healthy = True  # nothing was lost or failed on this boot
        self._boot: int | None = None
        self._thread: threading.Thread | None = None
        self.written = 0

    # lifecycle: whoever creates the shadow (the app's lifespan, in W3e-2) --------------------
    def start(self) -> None:
        """A boot row, then the worker. A database that refuses the boot row, or a thread that
        cannot start, leaves the shadow OFF (nothing is queued). Single-use: a second start
        raises."""
        with self._cond:
            if self._started:
                raise RuntimeError("a shadow is single-use: make a new one")
            self._started = True
        try:
            self._boot = ev.start_boot(self._db)
            thread = threading.Thread(target=self._run, name="watchdog-shadow", daemon=True)
            thread.start()
        except Exception as exc:  # noqa: BLE001 - the shadow is optional: off, one line
            log.warning("watchdog shadow: off, it did not start (%s)", type(exc).__name__)
            return
        self._thread = thread
        with self._cond:
            self._accepting = True

    def stop(self, join_s: float = STOP_JOIN_S) -> StopReport:
        """ONE deadline, `join_s`: close admission, wake the worker, join it. Touches no
        database. See the module's text."""
        report = StopReport()
        thread = self._thread
        if thread is None:
            return report
        with self._cond:
            self._accepting = False
            self._closing = True
            self._cond.notify_all()
        thread.join(join_s)
        with self._cond:
            if thread.is_alive():
                report.worker_alive = True
                self._abandoned = True
                report.skipped = sum(len(items) for _, items in self._pending)  # never asked
                self._taint_locked("worker_hung")
            report.tainted = not self._healthy
        return report

    # the tick's side ---------------------------------------------------------------------------
    def submit(self, items: Sequence[Item]) -> bool:
        """Snapshot, then a short lock; nothing else. False: not queued (not started, closed or
        full: counted)."""
        if not items:
            return False
        day = self._today()
        frozen: list[Item] = []
        refused: list[Item] = []
        for one in items:
            try:
                frozen.append(freeze_item(one))
            except (TypeError, ValueError):
                refused.append(one)
        with self._cond:
            if not self._accepting:
                return False
            if refused:
                self._lose_locked(refused, day)
                self._taint_locked("worker_failed", day)
            if not frozen:
                return False
            if len(self._pending) >= self._queue_max:
                self._lose_locked(frozen, day)
                self._taint_locked("queue_full", day)
                return False
            self._pending.append((day, tuple(frozen)))
            self._cond.notify()
        return True

    # state, under `_cond` -----------------------------------------------------------------------
    def _taint_locked(self, reason: TaintReason, day: str = "") -> None:
        self._healthy = False
        self._taints.add((reason, day or self._today()))

    def _lose_locked(self, items: Sequence[Item], day: str) -> None:
        self._healthy = False
        for one in items:
            key = (ev.word(one.hook), ev.word(one.kind))
            if key not in self._keys:
                if len(self._keys) >= KEYS_MAX:
                    key = ("other", "other")
                self._keys.add(key)
            self._lost[(*key, day)] += 1

    # the worker's side -------------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._closing:
                    self._cond.wait()
                if self._abandoned or (self._closing and not self._pending):
                    break
                day, batch = self._pending.popleft()
            try:
                results = self._ask(batch, day)
            except BaseException:  # noqa: BLE001 - the worker never dies on a bug of its own
                with self._cond:
                    self._lose_locked(batch, day)
                    self._taint_locked("worker_failed", day)
                continue
            self._flush(results)
        self._flush([], final=True)

    def _ask(self, batch: Sequence[Item], day: str) -> list[Result]:
        started = self._clock()
        out: list[Result] = []
        for n, item in enumerate(batch):
            if self._clock() - started >= self._budget_s:
                with self._cond:
                    self._lose_locked(batch[n:], day)
                    self._taint_locked("budget", day)
                break
            t0 = self._clock()
            try:
                answer = self._evaluate(item)
                outcome, dig = compare(item.core, answer)
            except Exception:  # noqa: BLE001 - a built-in that raises is an `error`, never an exception here
                outcome, dig = "error", ""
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

    def _flush(self, results: list[Result], *, final: bool = False) -> None:
        """ONE ordinary write transaction for the results and everything waiting. Never retried: a
        process lock not free at once, or a failed write, loses the batch and taints. The clean-stop
        mark rides in the final write, and only when the boot stayed healthy up to it."""
        with self._cond:
            if self._abandoned or self._boot is None:
                return
            lost, self._lost = self._lost, Counter()
            taints, self._taints = self._taints, set()
            stop = final and self._healthy
        if not (results or lost or taints or stop):
            return
        skipped = [(FEATURE, h, k, d, n) for (h, k, d), n in lost.items()]
        written = [(FEATURE, reason, day) for reason, day in taints]
        if not self._db.lock.acquire(blocking=False):  # busy NOW: no waiting, no loop
            self._requeue(lost, taints, "write_busy")
            return
        try:
            ev.record_batch(self._db, self._boot, results, written, skipped, stop=stop)
            self.written += len(results)
        except Exception as exc:  # noqa: BLE001 - a failed write is a taint
            self._requeue(lost, taints, "write_failed")
            log.warning("watchdog shadow: a write failed (%s)", type(exc).__name__)
        finally:
            self._db.lock.release()

    def _requeue(
        self,
        lost: Counter[tuple[str, str, str]],
        taints: set[tuple[TaintReason, str]],
        reason: TaintReason,
    ) -> None:
        """What was waiting stays waiting (merged, never copied item by item); the lost write is a
        taint (its own results are gone)."""
        with self._cond:
            self._lost.update(lost)
            self._taints |= taints
            self._taint_locked(reason)
