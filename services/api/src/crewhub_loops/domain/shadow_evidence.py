"""CL-859 W3e-1: the writers of the shadow's evidence (`119_builtin_shadow.sql`), DORMANT: nothing
calls them yet.

A shadow compares a built-in's answer with core's on the same frozen facts and RECORDS what it
saw; it never acts on it. These
functions are the only writers of the four tables. They run inside a `write_tx` the caller opened
(`record_batch` opens one), and
they never use an upsert or OR REPLACE: the counter is UPDATE-then-INSERT (its trigger refuses a
count that does not go up), a case
and a taint are plain INSERTs (their triggers refuse a second of the same id and any change).

Only fixed words and numbers are stored: a feature id, a hook, a kind, an outcome, a day, a boot,
a count and a digest of the two answers.
Never a ticket, a person, a name or a text.

The DAY of a row is the day the thing happened, not the day it was written: a result carries the day
of its comparison, a loss the day of the drop, a taint the day it was raised (`Result.day`, the
`skipped` and `taints` entries of `record_batch`); only a caller that gives none gets the
batch's own time, read ONCE per batch (so its own writing never splits a batch over midnight)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, Literal

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso

Outcome = Literal["equal", "differ", "missing", "error", "skipped"]
OUTCOMES: Final[tuple[Outcome, ...]] = ("equal", "differ", "missing", "error", "skipped")
TaintReason = Literal[
    "write_busy",
    "write_failed",
    "worker_hung",
    "queue_full",
    "budget",
    "worker_failed",
    "stopped_early",
]
TAINT_REASONS: Final[tuple[TaintReason, ...]] = (
    "write_busy",
    "write_failed",
    "worker_hung",
    "queue_full",
    "budget",
    "worker_failed",
    "stopped_early",
)
FEATURES: Final = frozenset({"watchdog-nudge", "release-report"})
CASES_PER_KEY = (
    20  # case rows per (feature, hook, kind, outcome) in one boot; the counter goes on counting
)
_WORD = re.compile(r"[a-z][a-z0-9_]{0,31}")


def word(value: str) -> str:
    """A hook or kind word as stored: lower-case letters, digits and underscores; anything else is
    `other`."""
    return value if _WORD.fullmatch(value) else "other"


@dataclass(frozen=True)
class Result:
    """One comparison, as the worker hands it over: a counter step and, for a non-equal or slow
    one, a case."""

    feature_id: str
    hook: str
    kind: str
    outcome: Outcome
    digest: str = ""  # sha256 of the two answers (hex); empty: no case is wanted
    slow: bool = False
    day: str = ""  # the UTC day of the comparison; empty: the batch's own day


def start_boot(db: Database) -> int:
    """A new boot row (its id is the database's, monotonic). Returns the id."""
    with write_tx(db) as tx:
        cur = tx.execute("INSERT INTO builtin_shadow_boots (started_at) VALUES (?)", (now_iso(),))
        boot = cur.lastrowid
    if boot is None:  # an INSERT always sets it; a refusal raised above
        raise RuntimeError("no boot id")
    return int(boot)


def stop_boot(tx: Tx, boot_id: int) -> None:
    """The clean stop of a boot, once. A boot with no stop is an unclean one."""
    tx.execute(
        "UPDATE builtin_shadow_boots SET stopped_at = ? WHERE boot_id = ? AND stopped_at IS NULL",
        (now_iso(), boot_id),
    )


def today() -> str:
    """The UTC day now (what a caller captures at the moment of an event)."""
    return now_iso()[:10]


def raise_counter(
    tx: Tx,
    boot_id: int,
    feature_id: str,
    hook: str,
    kind: str,
    outcome: Outcome,
    n: int = 1,
    day: str = "",
) -> None:
    """UPDATE-then-INSERT: the counter of the key goes up by `n`, or is created with `n`."""
    if n < 1 or outcome not in OUTCOMES or feature_id not in FEATURES:
        raise ValueError("a counter step is at least 1, of a known outcome and feature")
    key = (feature_id, word(hook), word(kind), outcome, day or today(), boot_id)
    moved = tx.execute(
        "UPDATE builtin_shadow SET count = count + ? WHERE feature_id = ? AND hook = ? AND kind = ?"
        " AND outcome = ? AND day = ? AND boot_id = ?",
        (n, *key),
    )
    if moved.rowcount == 0:
        tx.execute(
            "INSERT INTO builtin_shadow (feature_id, hook, kind, outcome, day, boot_id, count)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*key, n),
        )


def add_case(tx: Tx, boot_id: int, result: Result, stamp: str = "") -> bool:
    """A case row for a non-equal or slow result, unless the key already holds `CASES_PER_KEY` in
    this boot.
    Returns whether a row was written."""
    hook, kind = word(result.hook), word(result.kind)
    held = tx.query_one(
        "SELECT count(*) AS n FROM builtin_shadow_cases WHERE feature_id = ? AND hook = ?"
        " AND kind = ? AND outcome = ? AND boot_id = ?",
        (result.feature_id, hook, kind, result.outcome, boot_id),
    )
    if held is not None and int(held["n"]) >= CASES_PER_KEY:
        return False
    tx.execute(
        "INSERT INTO builtin_shadow_cases (id, feature_id, hook, kind, outcome, slow, digest, day,"
        " boot_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            uuid.uuid4().hex,
            result.feature_id,
            hook,
            kind,
            result.outcome,
            1 if result.slow else 0,
            result.digest,
            result.day or stamp[:10] or today(),
            boot_id,
            stamp or now_iso(),
        ),
    )
    return True


def add_taint(
    tx: Tx, boot_id: int, feature_id: str, reason: TaintReason, day: str = "", stamp: str = ""
) -> None:
    if reason not in TAINT_REASONS or feature_id not in FEATURES:
        raise ValueError("a taint has a known reason and feature")
    tx.execute(
        "INSERT INTO builtin_shadow_taints (id, feature_id, reason, day, boot_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            uuid.uuid4().hex,
            feature_id,
            reason,
            day or stamp[:10] or today(),
            boot_id,
            stamp or now_iso(),
        ),
    )


def record_batch(
    db: Database,
    boot_id: int,
    results: Iterable[Result],
    taints: Iterable[tuple[str, TaintReason, str]] = (),
    skipped: Iterable[tuple[str, str, str, str, int]] = (),
    *,
    stop: bool | Callable[[], bool] = False,
) -> None:
    """ONE ordinary write transaction for a batch: its counters, its cases, its taints
    (feature, reason, day) and its skipped counts (feature, hook, kind, day, n). A failure rolls the
    whole batch back and is the caller's to count as a taint: nothing here retries. `stop` marks
    the boot's clean stop in the same transaction; a callable is asked INSIDE the transaction, once
    SQLite's write lock is held (it may raise to roll the whole batch back, or return False). The
    batch's own time is read once."""
    stamp = now_iso()
    with write_tx(db) as tx:
        mark = stop() if callable(stop) else stop
        for r in results:
            raise_counter(
                tx, boot_id, r.feature_id, r.hook, r.kind, r.outcome, 1, r.day or stamp[:10]
            )
            if r.digest and (r.outcome != "equal" or r.slow):
                add_case(tx, boot_id, r, stamp)
        for feature_id, hook, kind, day, n in skipped:
            raise_counter(tx, boot_id, feature_id, hook, kind, "skipped", n, day or stamp[:10])
        for feature_id, reason, day in taints:
            add_taint(tx, boot_id, feature_id, reason, day, stamp)
        if mark:
            stop_boot(tx, boot_id)


# ---- the window: when the comparison counts ------------------------------------------------------

# What the shadow must have SEEN before a comparison window means anything (CL-859 W3e-2): every
# hook, and for each every decision type and reason the built-in decides. A piece of W3e-2 may be
# deployed alone; the window counts only from the moment all four hooks are live. This table is
# the one list (the owner's card prints it literally).
REQUIRED_COVERAGE: Final[dict[str, tuple[str, ...]]] = {
    "on_observation": ("resume", "onset_attention", "onset_stalled", "nudge", "escalate"),
    "on_planned_scan": ("planned",),
    "delivery_check": (
        "stalled",
        "attention",
        "stalled_unanswered",
        "planned_stale",
        "planned_stale_late",
    ),
    "compose_nudge": (
        "stall",
        "attention",
        "unanswered",
        "alert",
        "planned_agent",
        "planned_coordinator",
    ),
}


@dataclass(frozen=True)
class Window:
    """`start_boot`: the first boot from which every hook has been live (None: not yet). `missing`:
    the (hook, kind) pairs of `REQUIRED_COVERAGE` with no compared answer since then. `ready`: a
    window exists and nothing is missing."""

    start_boot: int | None
    missing: tuple[tuple[str, str], ...]

    @property
    def ready(self) -> bool:
        return self.start_boot is not None and not self.missing


def window(reader: Reader) -> Window:
    """Read the counters (never writes). A hook is live in the first boot that compared anything
    for it (a skipped answer is no comparison); the window starts at the latest of those four."""
    first: dict[str, int] = {}
    for r in reader.query(
        "SELECT hook, min(boot_id) AS first FROM builtin_shadow"
        " WHERE feature_id = 'watchdog-nudge' AND outcome != 'skipped' GROUP BY hook"
    ):
        first[str(r["hook"])] = int(r["first"])
    live = [first.get(hook) for hook in REQUIRED_COVERAGE]
    start = None if None in live else max(b for b in live if b is not None)
    if start is None:
        return Window(None, tuple((h, k) for h, kinds in REQUIRED_COVERAGE.items() for k in kinds))
    seen = {
        (str(r["hook"]), str(r["kind"]))
        for r in reader.query(
            "SELECT DISTINCT hook, kind FROM builtin_shadow WHERE feature_id = 'watchdog-nudge'"
            " AND outcome != 'skipped' AND boot_id >= ?",
            (start,),
        )
    }
    return Window(
        start,
        tuple(
            (h, k) for h, kinds in REQUIRED_COVERAGE.items() for k in kinds if (h, k) not in seen
        ),
    )
