"""CL-853 B3a: WRITE_INVENTORY (`scripts/write_roads.py`): the governed writers (pairs of writer and table)
that some road reaches without a write scope, and the tables of other database files, equal their pinned
lists. Each case plants one miss in a small fixture (sources are strings; nothing runs) and the check must
name it; a road that cannot be read is a road start, never SCOPED. The real package is judged by the check
step of `check.sh` (`scripts/check_write_inventory.py`), as for B2b."""

import sys
from pathlib import Path

import pytest

import crewhub_loops

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import write_roads as wr  # noqa: E402
import write_scan as ws  # noqa: E402


@pytest.mark.parametrize("case", wr.CASES, ids=[c.label for c in wr.CASES])
def test_the_inventory_names_each_planted_miss_and_holds_on_a_clean_tree(case: wr.Case) -> None:
    assert wr.run_case(case) == []


@pytest.mark.parametrize("case", wr.READER_CASES, ids=[c[0] for c in wr.READER_CASES])
def test_a_pinned_list_is_read_by_the_rules_of_the_growth_check(
    case: tuple[str, bytes, str],
) -> None:
    assert wr.run_reader(case) == []


SCOPED_FILE = SCRIPTS / "write-scoped-writers.txt"
SRC = Path(crewhub_loops.__file__).parent


def test_the_scoped_list_parses_and_a_caller_form_names_a_module_level_function() -> None:
    lines = wr.read_lines(SCOPED_FILE)
    entries, problems = wr.parse_scoped(lines)
    assert problems == []
    assert len(entries) == len(lines) == 6
    for e in entries.values():
        if (
            e.caller != wr.NONE
        ):  # a method can be overridden: only a module-level function takes the caller form
            assert e.writer.count("::") == 1 and "." not in e.writer.split("::")[1]


def test_the_named_text_and_the_runner_are_pinned_to_the_journals_own_places() -> None:
    assert ws.NAMED_TEXTS == {"domain/write_journal.py::_trigger_sql.<locals>.row"}
    s = ws.Scanner()
    s.add_module(
        "domain/write_journal.py", (SRC / "domain/write_journal.py").read_text(encoding="utf-8")
    )
    s.analyse()
    assert s.funcs["domain/write_journal.py::_trigger_sql.<locals>.row"].unplaced
    assert not [
        u for u in s.funcs.values() if u.problems and u.ident != "domain/write_journal.py::_run"
    ]


def test_a_trigger_that_writes_through_a_comment_still_reaches_its_governed_table() -> None:
    import sqlite3

    import check_write_sites as cws

    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE tickets(id, status); CREATE TABLE zz(a);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE /* hidden */ tickets SET status = 'x'; END;"
    )
    assert cws.trigger_closure(c, frozenset({"tickets"})) == {"zz": {"tickets"}}
    assert cws.trigger_problems(c) == []


def test_a_dash_dash_inside_a_string_is_no_comment_and_an_unreadable_target_is_a_problem() -> None:
    import sqlite3

    import check_write_sites as cws

    assert ws.strip_comments("UPDATE tickets SET a = '--' -- note\nWHERE b = 1") == (
        "UPDATE tickets SET a = '--' \nWHERE b = 1"
    )
    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE zz(a); CREATE TABLE tickets(id);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE zz SET a = (SELECT 1 FROM tickets) WHERE a = 'x update'; END;"
    )
    assert cws.trigger_problems(c)


def test_the_inventory_of_the_program_reports_the_trigger_problems_of_the_schema() -> None:
    import inspect  # noqa: PLC0415

    import check_write_inventory as cwi  # noqa: PLC0415

    assert "cws.trigger_problems(conn)" in inspect.getsource(cwi.inventory)
