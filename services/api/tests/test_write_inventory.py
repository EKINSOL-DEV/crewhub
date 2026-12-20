"""CL-853 B3a: WRITE_INVENTORY (`scripts/write_roads.py`): the governed writers (pairs of writer and table)
that some road reaches without a write scope, and the tables of other database files, equal their pinned
lists. Each case plants one miss in a small fixture (sources are strings; nothing runs) and the check must
name it; a road that cannot be read is a road start, never SCOPED. The real package is judged by the check
step of `check.sh` (`scripts/check_write_inventory.py`), as for B2b."""

import sys
from pathlib import Path

import pytest

import crewhub_loops  # noqa: F401

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import write_roads as wr  # noqa: E402


@pytest.mark.parametrize("case", wr.CASES, ids=[c.label for c in wr.CASES])
def test_the_inventory_names_each_planted_miss_and_holds_on_a_clean_tree(case: wr.Case) -> None:
    assert wr.run_case(case) == []


@pytest.mark.parametrize("case", wr.READER_CASES, ids=[c[0] for c in wr.READER_CASES])
def test_a_pinned_list_is_read_by_the_rules_of_the_growth_check(
    case: tuple[str, bytes, str],
) -> None:
    assert wr.run_reader(case) == []
