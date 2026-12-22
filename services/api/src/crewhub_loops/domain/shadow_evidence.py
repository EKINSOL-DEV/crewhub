"""CL-859 W3e: the shadow's evidence and its comparison window (migrations 119 and 121).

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


class _Commit:
    """A commit guard can roll a write back without raising into its caller."""

    done = False

    def __call__(self) -> None:
        self.done = True


class BatchReceipt:
    """Keep the original commit acknowledgement visible if the writer is interrupted."""

    _commit: _Commit | None = None

    @property
    def committed(self) -> bool:
        return self._commit is not None and self._commit.done


def _require_insert(count: int) -> None:
    """A trigger can ignore the insert and leave the previous boot's row id in place."""
    if count != 1:
        raise RuntimeError("Incomplete shadow evidence")


def start_boot(db: Database, *, owner: str = "watchdog-nudge") -> int:
    """A new boot row (its id is the database's, monotonic). Returns the id."""
    committed = _Commit()
    with write_tx(db, after_commit=committed) as tx:
        cur = tx.execute(
            "INSERT INTO builtin_shadow_boots (started_at, feature_id) VALUES (?, ?)",
            (now_iso(), owner),
        )
        _require_insert(cur.rowcount)
        boot = cur.lastrowid
    if boot is None or not committed.done:
        raise RuntimeError("no boot id")
    return int(boot)


def _require_owner(tx: Tx, boot_id: int, owner: str, *, require_open: bool = False) -> bool:
    """Check the worker independently of its data and return whether it has stopped."""
    row = tx.query_one(
        "SELECT stopped_at FROM builtin_shadow_boots WHERE boot_id = ? AND feature_id = ?",
        (boot_id, owner),
    )
    if row is None:
        raise ValueError("wrong shadow boot owner")
    if require_open and row["stopped_at"] is not None:
        raise ValueError("shadow boot ended")
    return row["stopped_at"] is not None


def stop_boot(tx: Tx, boot_id: int, *, owner: str = "watchdog-nudge") -> None:
    """The clean stop of a boot, once. A boot with no stop is an unclean one."""
    changed = tx.execute(
        "UPDATE builtin_shadow_boots SET stopped_at = ?"
        " WHERE boot_id = ? AND feature_id = ? AND stopped_at IS NULL",
        (now_iso(), boot_id, owner),
    )
    if not changed.rowcount and not _require_owner(tx, boot_id, owner):
        raise RuntimeError("Incomplete shadow evidence")


@dataclass(frozen=True)
class ReportProgress:
    """One report boot. Its counters and taints only grow and its stop is set once."""

    stopped: bool
    confirmed: int | None
    outcomes: int
    compared: int
    taints: int

    def matches(self, expected: int) -> bool:
        return self.stopped and not self.taints and self.outcomes == self.compared == expected


def report_progress(reader: Reader, boot_id: int) -> ReportProgress:
    """One snapshot, including every outcome even if its label is unknown."""
    row = reader.query_one(
        "SELECT b.stopped_at, b.report_confirmed_count,"
        " COALESCE(SUM(s.count), 0) AS outcomes,"
        " COALESCE(SUM(CASE WHEN s.feature_id = b.feature_id"
        " AND s.hook = 'compose_release_report' AND s.kind IN ('full', 'keys_only')"
        " AND s.outcome IN ('equal', 'differ') THEN s.count ELSE 0 END), 0) AS compared,"
        " (SELECT COUNT(*) FROM builtin_shadow_taints WHERE boot_id = b.boot_id) AS taints"
        " FROM builtin_shadow_boots b LEFT JOIN builtin_shadow s ON s.boot_id = b.boot_id"
        " WHERE b.boot_id = ? AND b.feature_id = 'release-report' GROUP BY b.boot_id",
        (boot_id,),
    )
    if row is None:
        raise ValueError("No report boot")
    return ReportProgress(
        row["stopped_at"] is not None,
        row["report_confirmed_count"],
        row["outcomes"],
        row["compared"],
        row["taints"],
    )


def confirm_report_drain(
    db: Database, boot_id: int, expected: int, in_time: Callable[[], bool]
) -> None:
    """Attest to a completed stop after checking its deadline and admitted count."""
    committed = _Commit()
    with write_tx(db, after_commit=committed) as tx:
        progress = report_progress(tx, boot_id)
        if not progress.matches(expected) or not in_time():
            raise RuntimeError("Unconfirmed report drain")
        changed = tx.execute(
            "UPDATE builtin_shadow_boots SET report_confirmed_count = ?"
            " WHERE boot_id = ? AND feature_id = 'release-report'"
            " AND stopped_at IS NOT NULL AND report_confirmed_count IS NULL",
            (expected, boot_id),
        )
        if changed.rowcount != 1:
            raise RuntimeError("Report confirmation refused")
    if not committed.done:
        raise RuntimeError("Report confirmation did not commit")


def report_drain_confirmed(reader: Reader, boot_id: int) -> bool:
    """Proof of a timely drain only. No claim about agreement, coverage or switching."""
    try:
        progress = report_progress(reader, boot_id)
        return progress.confirmed is not None and progress.matches(progress.confirmed)
    except Exception:  # noqa: BLE001 - a missing boot or unreadable evidence proves nothing
        return False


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
        inserted = tx.execute(
            "INSERT INTO builtin_shadow (feature_id, hook, kind, outcome, day, boot_id, count)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*key, n),
        )
        _require_insert(inserted.rowcount)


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
    inserted = tx.execute(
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
    _require_insert(inserted.rowcount)
    return True


def add_taint(
    tx: Tx, boot_id: int, feature_id: str, reason: TaintReason, day: str = "", stamp: str = ""
) -> None:
    if reason not in TAINT_REASONS or feature_id not in FEATURES:
        raise ValueError("a taint has a known reason and feature")
    inserted = tx.execute(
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
    _require_insert(inserted.rowcount)


def record_batch(
    db: Database,
    boot_id: int,
    results: Iterable[Result],
    taints: Iterable[tuple[str, TaintReason, str]] = (),
    skipped: Iterable[tuple[str, str, str, str, int]] = (),
    *,
    owner: str = "watchdog-nudge",
    require_open: bool = False,
    stop: bool | Callable[[], bool] = False,
    receipt: BatchReceipt | None = None,
) -> None:
    """ONE ordinary write transaction for a batch: its counters, its cases, its taints
    (feature, reason, day) and its skipped counts (feature, hook, kind, day, n). A failure rolls the
    whole batch back and is the caller's to count as a taint: nothing here retries. `stop` marks
    the boot's clean stop in the same transaction; a callable is asked INSIDE the transaction, once
    SQLite's write lock is held (it may raise to roll the whole batch back, or return False). The
    batch's own time is read once."""
    stamp = now_iso()
    committed = _Commit()
    if receipt is not None:
        if receipt._commit is not None:
            raise ValueError("shadow batch receipt already used")
        receipt._commit = committed
    with write_tx(db, after_commit=committed) as tx:
        _require_owner(tx, boot_id, owner, require_open=require_open)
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
            stop_boot(tx, boot_id, owner=owner)
    if not committed.done:
        raise RuntimeError("shadow batch did not commit")


# ---- the window: when the comparison counts ------------------------------------------------------

# One counter per Planned question. Only the coverage check expands its kind. Earlier
# single-level rows retain their original meaning, including on mixed-version windows.
PLANNED_KINDS: Final[dict[tuple[str, ...], str]] = {
    ("planned", "planned_early_agent"): "planned_due_agent",
    ("planned", "planned_early_coord"): "planned_due_coord",
    ("planned", "planned_early_agent", "planned_early_coord"): "planned_due_both",
    ("planned_held", "planned_early_agent"): "planned_held_agent",
    ("planned_held", "planned_early_coord"): "planned_held_coord",
    ("planned_held", "planned_early_agent", "planned_early_coord"): "planned_held_both",
}
_PLANNED_COVERAGE: Final = {kind: covers for covers, kind in PLANNED_KINDS.items()}

# Only flat multi-ticket batches count. A tick can offer one batch of each kind.
GROUPING_KINDS: Final = (
    "group_stall",
    "group_attention",
    "group_unanswered",
    "group_planned_agent",
    "group_planned_coordinator",
)

# What the shadow must have SEEN before a comparison window means anything (CL-859 W3e-2): every
# hook, and for each every decision type and reason the built-in decides. A piece of W3e-2 may be
# deployed alone; the window counts only from the moment all four hooks are live. This table is
# the one list (the owner's card prints it literally).
REQUIRED_COVERAGE: Final[dict[str, tuple[str, ...]]] = {
    # A previous `none` could mean a constant decline. Only fresh held stalls tested rules 8/9.
    "on_observation": ("onset_stalled", "nudge", "escalate", "stalled_held"),
    "on_planned_scan": ("planned", "planned_idle", "planned_early_agent", "planned_early_coord"),
    "delivery_check": (
        "stalled",
        "attention",
        "stalled_unanswered",
        "planned_stale",
        "planned_stale_late",
        "uncertain",
        "unroutable",
    ),
    "compose_nudge": (
        "stall",
        "attention",
        "unanswered",
        "alert",
        "planned_agent",
        "planned_coordinator",
        *GROUPING_KINDS,
    ),
}


# THE honest limit of this window, in the words the owner's window card prints (W4). It shrinks as
# the pieces of W3g land.
WINDOW_LIMIT: Final = (
    "the window compares the built-in's answer on the cases core offers. Of the Planned pass it"
    " proves the built-in's below-threshold test on the tickets core selects, per level, where such"
    " tickets occurred with a recipient free to be told (at most 200 per level per pass; more"
    " taints the boot); the 30 and 120 minutes, the minutes waited, the choice of tickets and the"
    " told records are core's and are not compared; the one-minute edge is met only when a 120"
    " second tick lands on it; a recipient inside its window hides its candidates from the test."
    " Grouping compares recipients and ordered ticket keys from multi-ticket batches before"
    " dispatch and Planned windows. It covers the partitions and attention splits encountered,"
    " with the coordinator as a role for attention and unanswered notices. Stall overflow is"
    " already deferred. For open stalls in nudge mode with an unattended or blocked lane,"
    " the built-in decides independently whether to hold, nudge or escalate. This covers"
    " the cases encountered before dispatch. It does not prove delivery, detection,"
    " resolution, attention on sight or idle tickets without an open episode."
)


@dataclass(frozen=True)
class Window:
    """`start_boot`: the first boot of the run of finished, clean boots that ends the evidence
    (None: there is none). `missing`: the (hook, kind) pairs of `REQUIRED_COVERAGE` with no
    COMPARED answer (equal or differ) in that run. `failed`: (hook, kind, outcome) of everything
    in the run, and in the boot that is running now, that is not an `equal` (a taint of the
    running boot is `("", "taint", reason)`). `ready`: a run exists, nothing is missing and
    nothing failed. `limit` is what even a ready window does not prove, for the owner's card."""

    start_boot: int | None
    missing: tuple[tuple[str, str], ...]
    failed: tuple[tuple[str, str, str], ...] = ()
    limit: str = WINDOW_LIMIT

    @property
    def ready(self) -> bool:
        return self.start_boot is not None and not self.missing and not self.failed


COMPARED = ("equal", "differ")  # the outcomes that are a comparison; the rest is never evidence


def window(reader: Reader, running: int | None = None) -> Window:
    """Read only watchdog runs. `running`: the boot id of THIS process's own shadow, the
    one boot that may be unfinished. A boot is ELIGIBLE when it ended with its clean stop mark,
    holds no taint, and compared (equal or differ) something for EACH of the four hooks in that
    same boot. The window is the run of consecutive eligible boots that ends at the latest boot
    before `running`; every other boot without a stop mark (a crash, a failed start, a tainted
    stop: they look the same) is NOT eligible, ends the run and restarts the window after it. The
    running boot is not judged for coverage, but a taint or a non-equal answer on it blocks the
    window too: what is known is never discarded. Coverage and failures count over the run."""
    every = tuple((h, k) for h, kinds in REQUIRED_COVERAGE.items() for k in kinds)
    boots = [
        (int(r["boot_id"]), r["stopped_at"] is not None)
        for r in reader.query(
            "SELECT boot_id, stopped_at FROM builtin_shadow_boots"
            " WHERE feature_id = 'watchdog-nudge' ORDER BY 1 DESC"
        )
    ]
    if running is not None:
        if not boots or boots[0] != (running, False):
            return Window(None, every)
        boots = boots[1:]
    tainted = {
        int(r["boot_id"])
        for r in reader.query(
            "SELECT DISTINCT boot_id FROM builtin_shadow_taints WHERE feature_id = 'watchdog-nudge'"
        )
    }
    marks_ok = ",".join("?" for _ in COMPARED)
    hooks_of: dict[int, set[str]] = {}
    for r in reader.query(
        "SELECT DISTINCT boot_id, hook FROM builtin_shadow WHERE feature_id = 'watchdog-nudge'"  # noqa: S608
        f" AND outcome IN ({marks_ok})",
        COMPARED,
    ):
        hooks_of.setdefault(int(r["boot_id"]), set()).add(str(r["hook"]))
    run: list[int] = []
    for boot, finished in boots:
        if finished and boot not in tainted and set(REQUIRED_COVERAGE) <= hooks_of.get(boot, set()):
            run.append(boot)
        else:
            break
    judged = list(run) + ([running] if running is not None else [])
    seen: set[tuple[str, str]] = set()
    failed: list[tuple[str, str, str]] = []
    if judged:
        marks = ",".join("?" for _ in judged)
        for r in reader.query(
            "SELECT boot_id, hook, kind, outcome FROM builtin_shadow"  # noqa: S608
            f" WHERE feature_id = 'watchdog-nudge' AND boot_id IN ({marks})"
            " GROUP BY boot_id, hook, kind, outcome ORDER BY hook, kind, outcome",
            tuple(judged),
        ):
            pair = (str(r["hook"]), str(r["kind"]))
            if r["outcome"] in COMPARED and int(r["boot_id"]) != running:
                hook, kind = pair
                if hook == "on_planned_scan":
                    seen.update((hook, k) for k in _PLANNED_COVERAGE.get(kind, (kind,)))
                else:
                    seen.add(pair)
            if r["outcome"] != "equal" and (*pair, str(r["outcome"])) not in failed:
                failed.append((*pair, str(r["outcome"])))
    if running is not None:
        for r in reader.query(
            "SELECT DISTINCT reason FROM builtin_shadow_taints WHERE boot_id = ?"
            " AND feature_id = 'watchdog-nudge' ORDER BY reason",
            (running,),
        ):
            failed.append(("", "taint", str(r["reason"])))
    if not run:
        return Window(None, every, tuple(failed))
    return Window(min(run), tuple(p for p in every if p not in seen), tuple(failed))


def _marker(reader: Reader, running: int, written: int) -> tuple[int, int, int, int] | None:
    """One statement covers every input that can change the window. Boots and taints
    are append-only, ownership is fixed and counters only increase (migrations 119 and 121).
    Include skips in the total, while counting only the worker's answers against written."""
    latest = reader.query_one(
        "SELECT boot_id, stopped_at,"
        " (SELECT COUNT(*) FROM builtin_shadow_boots WHERE feature_id = 'watchdog-nudge') AS boots,"
        " (SELECT COUNT(stopped_at) FROM builtin_shadow_boots"
        " WHERE feature_id = 'watchdog-nudge') AS stops,"
        " (SELECT COUNT(*) FROM builtin_shadow_taints"
        " WHERE feature_id = 'watchdog-nudge') AS taints,"
        " (SELECT COALESCE(SUM(count), 0) FROM builtin_shadow"
        " WHERE feature_id = 'watchdog-nudge') AS total,"
        " (SELECT COALESCE(SUM(count), 0) FROM builtin_shadow"
        " WHERE feature_id = 'watchdog-nudge' AND boot_id = ? AND outcome != 'skipped') AS written"
        " FROM builtin_shadow_boots WHERE feature_id = 'watchdog-nudge'"
        " ORDER BY boot_id DESC LIMIT 1",
        (running,),
    )
    if (
        latest is None
        or latest["boot_id"] != running
        or latest["stopped_at"] is not None
        or latest["written"] != written
    ):
        return None
    return latest["boots"], latest["stops"], latest["taints"], latest["total"]


def observed_window(reader: Reader, running: int, written: int) -> Window | None:
    """Bracket the failure scan. A lagging reader can catch up between statements.
    Reject evidence that changed or did not match the live boot throughout the scan."""
    before = _marker(reader, running, written)
    if before is None:
        return None
    evidence = window(reader, running)
    if _marker(reader, running, written) != before:
        return None

    # Only known labels leave the reader. A failure under an unknown label still blocks.
    failed: list[tuple[str, str, str]] = []
    for hook, kind, outcome in evidence.failed:
        if (hook, kind) == ("", "taint"):
            reason = outcome if outcome in TAINT_REASONS else "worker_failed"
            failed.append(("", "taint", reason))
            continue
        if hook not in REQUIRED_COVERAGE:
            hook = "other"
        if kind not in REQUIRED_COVERAGE.get(hook, ()) and not (
            hook == "on_planned_scan" and kind in _PLANNED_COVERAGE
        ):
            kind = "other"
        failed.append((hook, kind, outcome if outcome in OUTCOMES else "error"))
    return Window(evidence.start_boot, evidence.missing, tuple(failed))
