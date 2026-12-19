"""CL-853 B1: the shape of `scripts/write-uncovered-baseline.txt`: a reason per line, no duplicate, sorted, each group named
module::function table operation, and the table one the journal governs (a line for an ungoverned table could never be reached)."""

from pathlib import Path

from conftest import wj_baseline
from crewhub_loops.auth.write_catalogue import GOVERNED


def test_every_baseline_line_has_a_reason_a_valid_group_and_is_listed_once_in_order() -> None:
    lines = [
        raw
        for raw in (
            Path(__file__).resolve().parents[3] / "scripts" / "write-uncovered-baseline.txt"
        )
        .read_text(encoding="utf-8")
        .splitlines()
        if raw.strip() and not raw.startswith("#")
    ]
    keys = [raw.partition(" | ")[0].strip() for raw in lines]
    assert keys == sorted(set(keys)), "sorted, no duplicate"
    for raw in lines:
        key, sep, reason = raw.partition(" | ")
        assert sep and reason.strip(), f"no reason: {raw}"
        site, table, op = key.split(" ")
        assert "::" in site and not site.startswith("tests/"), raw
        assert table in GOVERNED and op in ("insert", "update", "delete"), raw
    assert set(wj_baseline()) == set(keys)
