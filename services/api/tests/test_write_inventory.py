"""CL-853 B3a: WRITE_INVENTORY (`scripts/write_roads.py`): the writers of governed tables that some road
reaches without a write scope, and the tables of other database files, equal their pinned lists. Each case
plants one miss in a small fixture (sources are strings; nothing runs) and the check must name it. The real
package is judged by the check step of `check.sh` (`scripts/check_write_inventory.py`), as for B2b."""

import sys
from pathlib import Path

import pytest

import crewhub_loops  # noqa: F401

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_baseline_growth as growth  # noqa: E402
import write_roads as wr  # noqa: E402


@pytest.mark.parametrize("case", wr.CASES, ids=[c[0] for c in wr.CASES])
def test_the_inventory_names_each_planted_miss_and_holds_on_a_clean_tree(case: tuple) -> None:  # type: ignore[type-arg]
    assert wr.run_case(case) == []


def test_both_pinned_lists_are_guarded_by_the_growth_check() -> None:
    assert "scripts/write-pending-writers.txt" in growth.FILES
    assert "scripts/write-other-databases.txt" in growth.FILES
