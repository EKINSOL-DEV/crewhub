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
Never a ticket, a person, a name or a text."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal

from crewhub_loops.db.connection import Database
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


def _day() -> str:
    return now_iso()[:10]


def raise_counter(
    tx: Tx, boot_id: int, feature_id: str, hook: str, kind: str, outcome: Outcome, n: int = 1
) -> None:
    """UPDATE-then-INSERT: the counter of the key goes up by `n`, or is created with `n`."""
    if n < 1 or outcome not in OUTCOMES or feature_id not in FEATURES:
        raise ValueError("a counter step is at least 1, of a known outcome and feature")
    key = (feature_id, word(hook), word(kind), outcome, _day(), boot_id)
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


def add_case(tx: Tx, boot_id: int, result: Result) -> bool:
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
            _day(),
            boot_id,
            now_iso(),
        ),
    )
    return True


def add_taint(tx: Tx, boot_id: int, feature_id: str, reason: TaintReason) -> None:
    if reason not in TAINT_REASONS or feature_id not in FEATURES:
        raise ValueError("a taint has a known reason and feature")
    tx.execute(
        "INSERT INTO builtin_shadow_taints (id, feature_id, reason, day, boot_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (uuid.uuid4().hex, feature_id, reason, _day(), boot_id, now_iso()),
    )


def record_batch(
    db: Database,
    boot_id: int,
    results: Iterable[Result],
    taints: Iterable[tuple[str, TaintReason]] = (),
    *,
    stop: bool = False,
) -> None:
    """ONE ordinary write transaction for a batch: its counters, its cases and its taints
    (feature, reason). A
    failure rolls the whole batch back and is the caller's to count as a taint: nothing here
    retries. `stop` marks the
    boot's clean stop in the same transaction."""
    with write_tx(db) as tx:
        for r in results:
            raise_counter(tx, boot_id, r.feature_id, r.hook, r.kind, r.outcome)
            if r.digest and (r.outcome != "equal" or r.slow):
                add_case(tx, boot_id, r)
        for feature_id, reason in taints:
            add_taint(tx, boot_id, feature_id, reason)
        if stop:
            stop_boot(tx, boot_id)
