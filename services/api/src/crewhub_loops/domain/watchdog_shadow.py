"""CL-859 W3e-1: the SHADOW of the `watchdog-nudge` built-in, DORMANT: no call site, nothing
starts it.

The idea (plan CL-859 §4.1): at a decision point core builds its facts, answers, and ACTS, exactly
as before. A shadow then asks the
built-in the same question on the same frozen facts, compares the two answers byte for byte, and
counts the outcome. The built-in's answer
is never used. This module is the whole mechanism, so that the slice that wires it (W3e-2) only
has to hand it `(hook, kind, facts, core's
answer)`:

* `Shadow.submit(items)`: the tick's side. ONE `put_nowait` of the tick's whole list; it never
waits, never reads the database and never
  runs the built-in. A full queue drops the list and counts it (`skipped`, taint `queue_full`).
* ONE worker thread (daemon) takes a list, asks `evaluate(item)` for each item (in W3e-2 that is
`Session.run_targeted`; here it is
  injected, so a test needs no plugin), compares, and writes the batch's evidence through the
  ordinary `write_tx`. Per list a TIME
  BUDGET (`BUDGET_S`, 200 ms): the items the budget did not reach are counted `skipped` and the
  batch is tainted (`budget`). A call
  slower than `SLOW_S` (50 ms) is flagged `slow` (a case row, even when equal). A thread cannot be
  interrupted, so a call that hangs is
  not stopped: `stop` gives up on it after a fixed short limit.
* The evidence write NEVER retries and never waits for the database's lock: if the lock is not
free at once, or the write fails, the
  batch's results are lost and that is a TAINT (`write_busy`, `write_failed`), kept in memory and
  written with the next batch that gets
  through. A window with a taint is not approved, so a lost write can never look like agreement.
* `stop(join_s)` NEVER blocks the shutdown for longer than `join_s`: a sentinel, a bounded join; a
worker still alive afterwards is
  counted (`worker_hung`, and the items still queued are counted `skipped`) and left to die with
  the process (it is a daemon and holds
  no lock while it runs a built-in). The clean-stop mark of the boot is written only when the
  worker really ended.
* Outcomes: `equal`, `differ`, `missing` (the built-in is absent, off or unavailable: never "no
difference"), `error` (it raised, or its
  answer is malformed), `skipped` (not asked: budget, a full queue, a hung worker).
* The kill switch is `Settings.watchdog_shadow`, read ONCE by whoever creates the shadow (the
start): off by default; this module does not
  read settings.

What is stored: counts by (feature, hook, kind, outcome, day, boot), and for a non-equal or slow
result a case with the sha256 of the two
canonical answers. Never a ticket key, a name or a text."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.shadow_evidence import Outcome, Result, TaintReason

log = logging.getLogger(__name__)

FEATURE: Final = "watchdog-nudge"
QUEUE_MAX = 50  # tick lists waiting for the worker; a full queue drops a list and counts it
BUDGET_S = 0.2  # the time the worker spends asking the built-in for ONE list of a tick
SLOW_S = 0.05  # a call slower than this is flagged
STOP_JOIN_S = 2.0  # how long a stop waits for the worker


@dataclass(frozen=True)
class Item:
    """One question: the hook asked, a kind word, the frozen facts (what the hook is called with,
    by name), and
    core's own answer to the same facts."""

    hook: str
    kind: str
    facts: dict[str, Any]
    core: object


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

    worker_alive: bool = False  # the worker did not end within the limit
    skipped: int = 0  # items still queued at the stop, counted `skipped`
    tainted: bool = False


class Shadow:
    def __init__(
        self,
        db: Database,
        evaluate: Callable[[Item], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        budget_s: float = BUDGET_S,
        slow_s: float = SLOW_S,
        queue_max: int = QUEUE_MAX,
    ) -> None:
        self._db = db
        self._evaluate = evaluate
        self._clock = clock
        self._budget_s = budget_s
        self._slow_s = slow_s
        self._queue: queue.Queue[Sequence[Item] | None] = queue.Queue(maxsize=queue_max)
        self._lock = threading.Lock()  # the counters below
        self._lost: list[Result] = []  # skipped items waiting to be written with the next batch
        self._taints: list[TaintReason] = []  # taints waiting to be written
        self._said: set[tuple[str, str, str]] = set()
        self._boot: int | None = None
        self._thread: threading.Thread | None = None
        self._ending = threading.Event()
        self.written = 0

    # lifecycle: whoever creates the shadow (the app's lifespan, in W3e-2) --------------------
    def start(self) -> None:
        """A boot row, then the worker. A database that refuses the boot row leaves the shadow OFF
        (nothing is queued)."""
        if self._thread is not None:
            return
        try:
            self._boot = ev.start_boot(self._db)
        except Exception as exc:  # noqa: BLE001 - the shadow is optional: off, one line
            log.warning(
                "watchdog shadow: off, the boot could not be recorded (%s)", type(exc).__name__
            )
            return
        thread = threading.Thread(target=self._run, name="watchdog-shadow", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self, join_s: float = STOP_JOIN_S) -> StopReport:
        """Never longer than about `join_s`. See the module's text."""
        report = StopReport()
        thread, boot = self._thread, self._boot
        if thread is None or boot is None:
            return report
        self._ending.set()  # the worker leaves after its current list, even if no sentinel fits
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        thread.join(join_s)
        report.skipped = self._drain_counting_skipped()  # lists nobody will ask about now
        if thread.is_alive():
            report.worker_alive = True
            self._taint("worker_hung")
        elif report.skipped or self._lost:
            self._taint("stopped_early")
        self._thread = None
        report.tainted = bool(self._taints)
        # what the worker could not write, and the boot's clean stop (only when the worker ended)
        self._flush(boot, [], stop=not report.worker_alive)
        return report

    # the tick's side ---------------------------------------------------------------------------
    def submit(self, items: Sequence[Item]) -> bool:
        """ONE `put_nowait`; nothing else. False: not queued (not started, or full: counted)."""
        if self._thread is None or not items:
            return False
        try:
            self._queue.put_nowait(tuple(items))
        except queue.Full:
            with self._lock:
                self._lost.extend(self._skipped(i) for i in items)
                self._taints.append("queue_full")
            return False
        return True

    # the worker's side -------------------------------------------------------------------------
    def _run(self) -> None:
        boot = self._boot
        if boot is None:
            return
        while True:
            batch = self._queue.get()
            if batch is None:
                return
            try:
                results = self._ask(batch)
            except BaseException:  # noqa: BLE001 - the worker never dies on a bug of its own: counted, the next list goes on
                self._taint("worker_failed")
                continue
            self._flush(boot, results)
            if self._ending.is_set():  # the stop gave up on us (it drained the sentinel): leave now
                return

    @staticmethod
    def _skipped(item: Item) -> Result:
        return Result(FEATURE, item.hook, item.kind, "skipped")

    def _ask(self, batch: Sequence[Item]) -> list[Result]:
        started = self._clock()
        out: list[Result] = []
        for n, item in enumerate(batch):
            if self._clock() - started > self._budget_s:
                out.extend(self._skipped(i) for i in batch[n:])
                self._taint("budget")
                break
            t0 = self._clock()
            try:
                answer = self._evaluate(item)
                outcome, dig = compare(item.core, answer)
            except Exception:  # noqa: BLE001 - a built-in that raises is an `error`, never an exception here
                outcome, dig = "error", ""
            slow = self._clock() - t0 > self._slow_s
            out.append(Result(FEATURE, item.hook, item.kind, outcome, dig, slow))
            self._say(item, outcome)
        return out

    def _say(self, item: Item, outcome: str) -> None:
        """ONE log line per (hook, kind, outcome) per process, non-equal only: fixed words."""
        if outcome == "equal":
            return
        key = (ev.word(item.hook), ev.word(item.kind), outcome)
        with self._lock:
            if key in self._said:
                return
            self._said.add(key)
        log.warning("watchdog shadow: %s %s %s", *key)

    def _taint(self, reason: TaintReason) -> None:
        with self._lock:
            self._taints.append(reason)

    def _drain_counting_skipped(self) -> int:
        n = 0
        while True:
            try:
                batch = self._queue.get_nowait()
            except queue.Empty:
                return n
            for item in batch or ():
                with self._lock:
                    self._lost.append(self._skipped(item))
                n += 1

    def _flush(self, boot: int, results: list[Result], *, stop: bool = False) -> None:
        """ONE ordinary write transaction for the results and everything waiting. Never retried: a
        lock not free at once, or a failed write, loses the batch and taints."""
        with self._lock:
            lost, self._lost = self._lost, []
            taints, self._taints = self._taints, []
        batch = [*results, *lost]
        if not batch and not taints and not stop:
            return
        if not self._db.lock.acquire(blocking=False):  # busy NOW: no waiting, no loop
            self._requeue(lost, taints, "write_busy")
            return
        try:
            ev.record_batch(self._db, boot, batch, [(FEATURE, t) for t in taints], stop=stop)
            self.written += len(batch)
        except Exception as exc:  # noqa: BLE001 - a failed write is a taint
            self._requeue(lost, taints, "write_failed")
            log.warning("watchdog shadow: a write failed (%s)", type(exc).__name__)
        finally:
            self._db.lock.release()

    def _requeue(self, lost: list[Result], taints: list[TaintReason], reason: TaintReason) -> None:
        """What was waiting stays waiting; the lost write is a taint (its own results are gone)."""
        with self._lock:
            self._lost = [*lost, *self._lost]
            self._taints = [*taints, reason, *self._taints]
