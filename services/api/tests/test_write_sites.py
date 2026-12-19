"""CL-853 B2b: the scanner of governed write sites and the check that compares it with the test run's seen
file (`scripts/write_scan.py`, `scripts/check_write_sites.py`). Sources are strings; nothing runs."""

import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_write_sites as cws  # noqa: E402
import write_scan as ws  # noqa: E402

GOV = frozenset({"tickets", "ticket_labels"})


def scan(**modules: str) -> ws.Scanner:
    scanner = ws.Scanner()
    for name, text in modules.items():
        scanner.add_module(f"{name}.py", text)
    scanner.analyse()
    return scanner


def doc(issuers: list[str], **over: Any) -> dict[str, Any]:
    base = {
        "version": 1,
        "complete": True,
        "workers_started": 4,
        "workers_reported": 4,
        "collected": 5000,
        "args": ["tests"],
        "issuers": issuers,
    }
    return {**base, **over}


SITE = "def move(tx, t):\n    tx.execute('UPDATE tickets SET status = ? WHERE id = ?', (1, t))\n"


def judge(scanner: ws.Scanner, seen: Any, tmp: Path, **kw: Any) -> list[str]:
    problems, _summary = cws.judge(
        scanner,
        seen,
        GOV,
        kw.pop("closure", {}),
        kw.pop("baseline", {}),
        kw.pop("generic", []),
        tmp,
        **kw,
    )
    return problems


def test_the_scanner_reads_a_statement_through_constants_f_strings_names_and_concatenation() -> (
    None
):
    s = scan(
        a=(
            "SQL = 'DELETE FROM ticket_labels WHERE ticket_id = ?'\n"
            "def one(tx):\n    tx.execute(SQL, (1,))\n"
            "def two(tx, x):\n    q = 'UPDATE ' + 'tickets' + ' SET a = ?'\n    tx.execute(q + ' WHERE id = 1', (x,))\n"
            "def three(tx):\n    tx.execute(f'INSERT OR REPLACE INTO \"tickets\" (id) VALUES (?)', (1,))\n"
            "def four(tx):\n    return tx.query_one('UPDATE tickets SET a = 1 RETURNING id')\n"
        )
    )
    assert {i: sorted(f.writes) for i, f in s.funcs.items()} == {
        "a.py::one": ["ticket_labels"],
        "a.py::two": ["tickets"],
        "a.py::three": ["tickets"],
        "a.py::four": ["tickets"],
    }
    assert not any(f.unresolved or f.dynamic or f.forwards for f in s.funcs.values())


def test_the_scanner_resolves_a_dict_subscript_a_tuple_unpack_and_a_parameter_every_caller_gives_a_literal() -> (
    None
):
    s = scan(
        a=(
            "FLAGS = {'x': 'UPDATE agents SET x = ?', 'y': 'UPDATE agents SET y = ?'}\n"
            "def flag(tx, which):\n    tx.execute(FLAGS[which], (1,))\n"
            "def swap(tx, kind):\n"
            "    table, col = ('projects', 'id') if kind == 'p' else ('agents', 'pid')\n"
            "    tx.execute(f'UPDATE {table} SET image = ? WHERE {col} = ?', (1, 2))\n"
            "def _write(conn, table, row):\n    conn.execute(f'INSERT INTO {table} (a) VALUES (?)', (row,))\n"
            "def caller(conn):\n    _write(conn, 'claude_accounts', 1)\n    _write(conn, 'agent_lanes', 2)\n"
        )
    )
    assert sorted(s.funcs["a.py::flag"].writes) == ["agents"]
    assert sorted(s.funcs["a.py::swap"].writes) == ["agents", "projects"]
    assert sorted(s.funcs["a.py::_write"].writes) == ["agent_lanes", "claude_accounts"]
    assert not any(f.unresolved or f.dynamic for f in s.funcs.values())


def test_what_the_scanner_cannot_read_it_says() -> None:
    s = scan(
        a=(
            "def from_file(conn, path):\n    for statement in open(path):\n        conn.execute(statement)\n"
            "def _w(conn, table):\n    conn.execute(f'UPDATE {table} SET a = 1')\n"
            "def bad_caller(conn, name):\n    _w(conn, name)\n"
            "def forward(conn, sql):\n    conn.execute(sql)\n"
            "def lam(conn):\n    fetch = lambda sql, p: conn.execute(sql, p)\n    return fetch\n"
            "def not_sql(service, db):\n    service.execute(db, 1)\n"
        )
    )
    f = s.funcs
    assert f["a.py::from_file"].unresolved == 1
    assert f["a.py::_w"].dynamic == 1  # the caller's argument is no literal: the table stays `{}`
    assert f["a.py::forward"].forwards == 1 and f["a.py::forward"].unresolved == 0
    assert f["a.py::lam"].forwards == 1
    assert not (f["a.py::not_sql"].unresolved or f["a.py::not_sql"].forwards)


def test_a_temp_table_is_the_journals_own_and_a_main_table_is_not() -> None:
    s = scan(
        a="def f(c):\n    c.execute('DELETE FROM temp.write_journal')\n    c.execute('DELETE FROM main.tickets')\n"
    )
    assert s.funcs["a.py::f"].writes == {"tickets"}


def test_a_nested_function_counts_for_the_function_that_holds_it_as_the_journal_names_it() -> None:
    s = scan(
        a="def outer(tx):\n    def inner():\n        tx.execute('DELETE FROM tickets')\n    inner()\n"
    )
    assert sorted(s.funcs["a.py::outer"].writes) == ["tickets"]
    assert ws.issuer_of("a.py::outer.<locals>.inner") == "a.py::outer"
    assert ws.issuer_of("a.py::C.m.<locals>.<lambda>") == "a.py::C.m"


def test_a_site_a_test_run_reaches_passes_and_a_new_one_fails_by_name(tmp_path: Path) -> None:
    s = scan(a=SITE)
    assert judge(s, doc(["a.py::move"]), tmp_path) == []
    new = judge(s, doc([]), tmp_path)
    assert len(new) == 1 and new[0].startswith("NEW a.py::move writes tickets")
    assert judge(s, doc([]), tmp_path, fail_on_new=False) == []  # a report, not a refusal
    assert (
        judge(s, doc(["a.py::move.<locals>.inner"]), tmp_path) == []
    )  # a nested issuer is its outer


def test_a_baseline_line_is_stale_when_a_test_reaches_the_site_or_it_is_no_site(
    tmp_path: Path,
) -> None:
    s = scan(a=SITE)
    assert judge(s, doc([]), tmp_path, baseline={"a.py::move": "a real clock"}) == []
    stale = judge(s, doc(["a.py::move"]), tmp_path, baseline={"a.py::move": "a real clock"})
    assert len(stale) == 1 and stale[0].startswith("STALE baseline line a.py::move")
    gone = judge(s, doc(["a.py::move"]), tmp_path, baseline={"a.py::gone": "x"})
    assert len(gone) == 1 and "no governed write site" in gone[0]


def test_a_function_the_run_saw_that_the_scanner_does_not_list_fails(tmp_path: Path) -> None:
    s = scan(a=SITE)
    found = judge(s, doc(["a.py::move", "b.py::other"]), tmp_path)
    assert len(found) == 1 and "b.py::other" in found[0]


def test_a_missing_partial_or_narrowed_seen_file_fails_closed(tmp_path: Path) -> None:
    s = scan(a=SITE)
    for bad in (
        None,
        [],
        doc(["a.py::move"], complete=False),
        doc(["a.py::move"], workers_reported=3),
        doc(["a.py::move"], collected=12),
        doc(["a.py::move"], args=["test_one.py"]),
        doc(["a.py::move"], version=2),
        doc("a.py::move"),
    ):
        assert judge(s, bad, tmp_path), bad


def test_an_unresolved_or_unobserved_statement_fails_unless_its_line_is_in_the_baseline_and_a_line_locks_fail_on_new_sites(
    tmp_path: Path,
) -> None:
    unresolved = scan(a=SITE + "def f(conn, p):\n    for s in open(p):\n        conn.execute(s)\n")
    seen = doc(["a.py::move"])
    assert [p.split(":")[0] for p in judge(unresolved, seen, tmp_path)] == ["UNRESOLVED a.py"]
    line = {"a.py::f": "UNRESOLVED: statements read from a file"}
    assert judge(unresolved, seen, tmp_path, baseline=line, fail_on_new=False) == []
    locked = judge(unresolved, seen, tmp_path, baseline=line, fail_on_new=True)
    assert len(locked) == 1 and locked[0].startswith(
        "FAIL_ON_NEW_SITES cannot be on"
    )  # the lock, in code
    bare = scan(a="def move(conn):\n    conn.execute('UPDATE tickets SET a = 1')\n")
    assert judge(bare, doc(["a.py::move"]), tmp_path)[0].startswith("UNOBSERVED a.py::move")
    wrapped = scan(a=SITE + "def sneaky(conn):\n    from x import Tx\n    move(Tx(conn), 1)\n")
    assert judge(wrapped, seen, tmp_path)[0].startswith("UNOBSERVED a.py::sneaky -> a.py::move")
    held = {"a.py::move": "UNOBSERVED: a bare write"}
    assert judge(bare, doc(["a.py::move"]), tmp_path, baseline=held, fail_on_new=False) == []
    assert judge(bare, doc(["a.py::move"]), tmp_path, baseline=held)[0].startswith(
        "FAIL_ON_NEW_SITES cannot"
    )


def test_a_generic_executor_needs_a_listed_function_that_holds_such_a_statement_and_an_existing_test(
    tmp_path: Path,
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_it() -> None:\n    pass\n", encoding="utf-8"
    )
    s = scan(
        a=SITE + "def run(conn, sql):\n    conn.execute(sql)\n", b="def plain(tx):\n    pass\n"
    )
    entry = cws.Generic("a.py::run", "why", "guard", "tests/test_x.py::test_it")
    seen = doc(["a.py::move"])
    assert judge(s, seen, tmp_path, generic=[entry]) == []
    gone = cws.Generic("b.py::plain", "why", "guard", "tests/test_x.py::test_it")
    assert judge(s, seen, tmp_path, generic=[gone])[0].startswith(
        "STALE generic executor b.py::plain"
    )
    nothing = cws.Generic("a.py::run", "why", "guard", "tests/test_x.py::test_missing")
    assert "does not exist" in judge(s, seen, tmp_path, generic=[nothing])[0]
    for odd_ref in ("../x.py::test_it", "tests/../tests/test_x.py::test_it", "tests/test_x.py::it"):
        odd = cws.Generic(
            "a.py::run", "why", "guard", odd_ref
        )  # a ref that exists but is no plain one
        assert "does not exist" in judge(s, seen, tmp_path, generic=[odd])[0], odd_ref
    lines = cws.parse_generic(["a | b | c", "a | b | c | d"])
    assert len(lines[0]) == 1 and len(lines[1]) == 1


def test_a_table_whose_trigger_writes_a_governed_one_makes_its_writer_a_site(
    tmp_path: Path,
) -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE tickets (id); CREATE TABLE notes (id);"
        "CREATE TRIGGER t AFTER INSERT ON notes BEGIN UPDATE tickets SET id = 1; END;"
    )
    closure = cws.trigger_closure(conn, GOV)
    assert closure == {"notes": {"tickets"}}
    s = scan(a="def note(tx):\n    tx.execute('INSERT INTO notes (id) VALUES (1)')\n")
    assert [p.split(" writes")[0] for p in judge(s, doc([]), tmp_path, closure=closure)] == [
        "NEW a.py::note"
    ]


def test_the_pinned_lists_of_the_repository_parse_and_every_generic_test_exists() -> None:
    baseline, bad = cws.parse_baseline(cws.read_lines(cws.BASELINE))
    generic, bad_generic = cws.parse_generic(cws.read_lines(cws.GENERIC))
    assert bad == [] and bad_generic == []
    assert baseline == {}  # the first baseline of sites no test run reaches is empty
    assert len(generic) == 4
    for g in generic:
        assert cws.test_exists(Path(__file__).resolve().parents[1], g.test), g.test


def test_the_check_has_no_name_enforcing_and_its_switch_is_a_ci_gate_that_is_on() -> None:
    """`permission_check.ENFORCING` is the product's enforcement switch and stays OFF; this check's own
    switch has another name, so a search for the product's never lands here."""
    assert not hasattr(cws, "ENFORCING")
    assert "ENFORCING" not in Path(cws.__file__).read_text(encoding="utf-8")
    assert cws.FAIL_ON_NEW_SITES is True
