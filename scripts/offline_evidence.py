"""Summarize a sealed synthetic comparison fixture. Never open an application database."""

import json
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import deliveries, nudge_policy, nudge_text, reports
from crewhub_loops.domain import shadow_evidence as evidence
from crewhub_loops.domain.watchdog import WatchdogConfig
from crewhub_loops.domain.watchdog_shadow import compare
from crewhub_loops.hooks import nudge_views as views
from crewhub_loops.hooks.dispatch import Targeted

_MAX_BYTES = 2 * 1024 * 1024
_MAX_RUNS = 512
_WATCH = "watchdog-nudge"
_REPORT = "release-report"
_VARIANTS = ("full", "keys_only")

# A fixture carries aggregate counts only. There are no cases, digests or application records.
_TABLES = (
    (
        "CREATE TABLE builtin_shadow_boots (boot_id INTEGER PRIMARY KEY, feature_id TEXT NOT NULL,"
        " stopped_at INTEGER, report_confirmed_count INTEGER) STRICT"
    ),
    (
        "CREATE TABLE builtin_shadow (boot_id INTEGER NOT NULL, feature_id TEXT NOT NULL,"
        " hook TEXT NOT NULL, kind TEXT NOT NULL, outcome TEXT NOT NULL,"
        " count INTEGER NOT NULL) STRICT"
    ),
    (
        "CREATE TABLE builtin_shadow_taints (boot_id INTEGER NOT NULL,"
        " feature_id TEXT NOT NULL) STRICT"
    ),
)


class _FixtureError(ValueError):
    """The selected file cannot supply a valid synthetic snapshot."""


def _watchdog_samples(reader: ReadTx) -> Iterator[tuple[str, str, evidence.Outcome]]:
    """Compare four synthetic decisions. No hook or running worker is involved."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    cfg = WatchdogConfig(mode="nudge")
    step = nudge_policy.stalled_step(
        unattended=True,
        may=lambda: True,
        nudges=0,
        max_nudges=cfg.max_nudges,
        now=now,
        delivery_state=None,
        delivery_updated_at=None,
        escalate_after_min=cfg.escalate_after_nudge_min,
        escalated=False,
    )
    line = nudge_text.attention_line(tickets="DEMO-1", who="lane", minutes=30)
    # A single candidate with no previous notice. Only its age matters in this example.
    candidate = views.PlannedCandidate(
        "DEMO-1", "agent", "lane", 30, cfg.planned_agent_min, cfg.planned_window_min
    )
    due = candidate.waiting_min >= candidate.threshold_min
    choice = views.Eligibility(items=(views.EligibleItem(ticket_key="DEMO-1", level="agent"),))
    # Observe mode refuses delivery before any ticket lookup.
    allowed = deliveries.nudging_allowed(
        reader, "DEMO-1", replace(cfg, mode="observe"), "attention"
    )
    decision = views.Deny(reason="observe")
    answers = (
        ("on_observation", "nudge", step, views.Intervene(kind="nudge").kind),
        (
            "on_planned_scan",
            "planned",
            ((candidate.ticket_key, candidate.level),) if due else (),
            tuple((item.ticket_key, item.level) for item in choice.items),
        ),
        ("delivery_check", "attention", allowed, isinstance(decision, views.Allow)),
        (
            "compose_nudge",
            "attention",
            line,
            "postman: attention DEMO-1: lane blocked 30 min",
        ),
    )
    for hook, kind, expected, answer in answers:
        outcome, _ = compare(expected, Targeted("ok", answer))
        yield hook, kind, outcome


def _report_samples() -> Iterator[tuple[str, evidence.Outcome]]:
    """Compare all four saved fields for each selected variant. Vary only the key order."""
    keys = ("DEMO-1", "DEMO-2")
    preview = views.ReleaseReportComposition(
        title="Release sample",
        summary="Release sample published: 2 tickets",
        lines=("Release sample was published on 2026-01-01 (UTC) with 2 tickets.",),
        bullets=("DEMO-1 Search", "DEMO-2 Filters"),
        keys_only=keys,
    )
    reordered = replace(preview, keys_only=keys[::-1])
    for kind, answer in (
        ("full", reordered),
        ("keys_only", preview),
        ("keys_only", reordered),
    ):
        saved = preview.bullets if kind == "full" else keys
        shown = answer.bullets if kind == "full" else answer.keys_only
        expected = (
            preview.title,
            preview.summary,
            *reports.rendered_facts(preview.lines, saved),
        )
        actual = (
            answer.title,
            answer.summary,
            *reports.rendered_facts(answer.lines, shown),
        )
        outcome, _ = compare(expected, Targeted("ok", actual))
        yield kind, outcome


def example() -> bytes:
    """One partial watchdog window and one synthetically drained report run."""
    samples = list(_report_samples())
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA application_id = 0x43485345")
        db.execute("PRAGMA user_version = 1")
        for table in _TABLES:
            db.execute(table)
        db.executemany(
            "INSERT INTO builtin_shadow_boots VALUES (?,?,1,?)",
            [(1, _WATCH, None), (2, _REPORT, len(samples))],
        )
        db.executemany(
            "INSERT INTO builtin_shadow VALUES (1,?,?,?,?,1)",
            [(_WATCH, *row) for row in _watchdog_samples(ReadTx(db))],
        )
        db.executemany(
            "INSERT INTO builtin_shadow VALUES (2,?,'compose_release_report',?,?,1)",
            [(_REPORT, *row) for row in samples],
        )
        db.commit()
        return db.serialize()


def _seal(file: Path, info: os.stat_result) -> tuple[int, ...]:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o222
        or info.st_nlink != 1
        or not 100 <= info.st_size <= _MAX_BYTES
        or any(os.path.lexists(str(file) + suffix) for suffix in ("-wal", "-shm", "-journal"))
    ):
        raise _FixtureError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_header(data: bytes, length: int) -> None:
    if (
        len(data) != 100
        or not 100 <= length <= _MAX_BYTES
        or data[:16] != b"SQLite format 3\0"
        or data[18:20] != b"\x01\x01"
        or data[68:72] != b"CHSE"
        or int.from_bytes(data[60:64]) != 1
    ):
        raise _FixtureError
    page_size = int.from_bytes(data[16:18])
    if (65536 if page_size == 1 else page_size) * int.from_bytes(data[28:32]) != length:
        raise _FixtureError


def _snapshot(name: str) -> bytes:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}\.synthetic\.sqlite", name):
        raise _FixtureError
    file = Path(name)
    seal = _seal(file, file.lstat())
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(file, flags), "rb") as source:
        if _seal(file, os.fstat(source.fileno())) != seal:
            raise _FixtureError
        header = source.read(100)
        _check_header(header, seal[2])
        data = header + source.read(seal[2] - 100)
    if _seal(file, file.lstat()) != seal or len(data) != seal[2]:
        raise _FixtureError
    return data


def _validate(reader: ReadTx) -> None:
    schema = reader.query("SELECT sql FROM sqlite_schema LIMIT ?", (len(_TABLES) + 1,))
    if len(schema) != len(_TABLES) or {r[0] for r in schema} != set(_TABLES):
        raise _FixtureError
    if reader.query_tuples("PRAGMA quick_check(1)") != [("ok",)]:
        raise _FixtureError
    owners = {}
    boots = reader.query("SELECT * FROM builtin_shadow_boots LIMIT ?", (_MAX_RUNS + 1,))
    if len(boots) > _MAX_RUNS:
        raise _FixtureError
    for boot, owner, stopped, confirmed in boots:
        if (
            boot < 1
            or owner not in evidence.FEATURES
            or stopped not in (1, None)
            or (confirmed is not None and (owner != _REPORT or confirmed < 0 or not stopped))
        ):
            raise _FixtureError
        owners[boot] = owner
    for boot, owner in reader.query("SELECT * FROM builtin_shadow_taints"):
        if owners.get(boot) != owner:
            raise _FixtureError
    allowed = {(hook, kind) for hook, kinds in evidence.REQUIRED_COVERAGE.items() for kind in kinds}
    allowed.update(
        ("on_planned_scan", k) for k in ("planned_held", *evidence.PLANNED_KINDS.values())
    )
    report_counts: dict[int, int] = {}
    for boot, owner, hook, kind, outcome, count in reader.query("SELECT * FROM builtin_shadow"):
        if owners.get(boot) != owner or outcome not in evidence.OUTCOMES or count < 1:
            raise _FixtureError
        if owner == _REPORT:
            if hook != "compose_release_report" or kind not in _VARIANTS:
                raise _FixtureError
            # report_progress uses SQLite's signed 64-bit SUM per report run.
            report_counts[boot] = report_counts.get(boot, 0) + count
            if report_counts[boot] >= 1 << 63:
                raise _FixtureError
        elif (hook, kind) not in allowed:
            raise _FixtureError


def _latest(reader: ReadTx, owner: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT boot_id,stopped_at,(SELECT count(*) FROM builtin_shadow_taints t"
        " WHERE t.boot_id=b.boot_id) AS taints FROM builtin_shadow_boots b"
        " WHERE feature_id=? ORDER BY boot_id DESC LIMIT 1",
        (owner,),
    )


def _reports(reader: ReadTx) -> dict[str, object] | None:
    last = _latest(reader, _REPORT)
    if last is None:
        return None
    boot = last["boot_id"]
    progress = evidence.report_progress(reader, boot)
    by_kind = {kind: dict.fromkeys(evidence.OUTCOMES, 0) for kind in _VARIANTS}
    for kind, outcome, count in reader.query(
        "SELECT kind,outcome,sum(count) FROM builtin_shadow WHERE boot_id=? GROUP BY kind,outcome",
        (boot,),
    ):
        by_kind[kind][outcome] = count
    return {
        "stopped": progress.stopped,
        "taints": progress.taints,
        "confirmed_count": progress.confirmed,
        "outcomes": progress.outcomes,
        "compared": progress.compared,
        "drain_confirmed": evidence.report_drain_confirmed(reader, boot),
        "by_variant": by_kind,
    }


def summarize(data: bytes) -> dict[str, object]:
    """Accept an immutable snapshot, never a path, connection or running worker ID."""
    if type(data) is not bytes:
        raise _FixtureError
    _check_header(data[:100], len(data))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA temp_store = MEMORY")
        db.row_factory = sqlite3.Row
        reader = ReadTx(db)
        try:
            db.deserialize(data)
            db.execute("PRAGMA query_only = ON")
            _validate(reader)
        except sqlite3.DatabaseError as exc:
            raise _FixtureError from exc
        last = _latest(reader, _WATCH)
        window = evidence.window(reader)
        required = sum(map(len, evidence.REQUIRED_COVERAGE.values()))
        return {
            "scope": (
                "Synthetic history only. No plugin executed. "
                "With file input, historical_window_passes uses the counts in the file "
                "without repeating the comparisons. "
                "non_equal omits differences from excluded runs and is empty if the latest "
                "watchdog run is excluded. No live readiness or authority to switch."
            ),
            "watchdog": {
                "has_run": last is not None,
                "stopped": last["stopped_at"] == 1 if last else None,
                "taints": last["taints"] if last else None,
                "has_window": window.start_boot is not None,
                "historical_window_passes": window.ready,
                "required": required,
                "covered": required - len(window.missing),
                "missing_coverage": window.missing,
                "non_equal": window.failed,
                "limit": window.limit,
            },
            "release_report": _reports(reader),
        }


def _file_report(name: str) -> dict[str, object]:
    try:
        data = _snapshot(name)
    except OSError as exc:
        raise _FixtureError from exc
    return summarize(data)


def main(args: list[str]) -> int:
    usage = "Usage: offline_evidence.py --example | NAME.synthetic.sqlite"
    if args == ["--help"]:
        print(usage)
        return 0
    if len(args) != 1:
        print(usage, file=sys.stderr)
        return 2
    try:
        if args == ["--example"]:
            report = summarize(example())
        else:
            if not hasattr(os, "O_NOFOLLOW"):
                print("Sealed file input requires O_NOFOLLOW.", file=sys.stderr)
                return 1
            try:
                report = _file_report(args[0])
            except _FixtureError:
                print("Expected a sealed, standalone synthetic evidence fixture.", file=sys.stderr)
                return 2
        print(json.dumps(report, indent=2, allow_nan=False))
    except Exception:  # noqa: BLE001 - never disclose paths, data or internal exception text
        print("Could not produce the offline report.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
