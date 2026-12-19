"""CL-878: the shared SQLite connection is private to `Database`, and its two doors hold the lock.

`reading()` gives a `ReadTx` (no connection, no cursor; dead after its block and unusable from
another thread); `exclusive(reason)` is the one named door to the raw connection. A module outside
`db/` that names `_shared_conn` fails the scan below, with no list of exceptions: `tests/raw_conn.py`
is the only file of the tests that may (a second thread must meet the plugin authorizer)."""

import ast
import threading
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadWindowError

API = Path(__file__).resolve().parent.parent
NAME = "_shared_conn"


def _names(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if NAME not in text:  # (the cheap test first: the parse is for the few that hold the word)
        return False
    return any(
        (isinstance(n, ast.Attribute) and n.attr == NAME)
        or (isinstance(n, ast.Name) and n.id == NAME)
        for n in ast.walk(ast.parse(text))
    )


def test_no_module_outside_the_database_package_names_the_shared_connection() -> None:
    src = API / "src" / "crewhub_loops"
    found = [
        str(p.relative_to(API))
        for p in src.rglob("*.py")
        if "db" not in p.relative_to(src).parts[:1] and _names(p)
    ]
    found += [
        str(p.relative_to(API))
        for p in (API / "tests").rglob("*.py")
        if p.name not in ("raw_conn.py", "test_database_door.py") and _names(p)
    ]
    assert not found, f"use query/write/reading/exclusive, not the connection: {found}"


def _held_elsewhere(db: Database) -> bool:
    """Whether ANOTHER thread can take the lock now (an RLock owned by this thread proves
    nothing from this thread)."""
    got: list[bool] = []

    def probe() -> None:
        ok = db.lock.acquire(blocking=False)
        got.append(ok)
        if ok:
            db.lock.release()

    t = threading.Thread(target=probe)
    t.start()
    t.join(5)
    return not got[0]


def test_reading_and_exclusive_hold_the_lock_and_let_go_even_after_an_error() -> None:
    db = Database(":memory:")
    assert not _held_elsewhere(db)
    with db.reading() as window:
        assert _held_elsewhere(db)
        assert window.query_one("SELECT 1 AS n")["n"] == 1
    with pytest.raises(RuntimeError, match="boom"):
        with db.exclusive("a test of the door") as conn:
            assert _held_elsewhere(db)
            assert conn.execute("SELECT 2").fetchone()[0] == 2
            raise RuntimeError("boom")
    assert not _held_elsewhere(db)
    for blank in ("", "   "):
        with pytest.raises(ValueError, match="needs a reason"):
            with db.exclusive(blank):
                pass


def test_a_read_window_is_dead_after_its_block_and_refuses_another_thread() -> None:
    db = Database(":memory:")
    refused: list[bool] = []
    with db.reading() as window:

        def elsewhere() -> None:
            for use in (window.query, window.query_one, window.query_tuples):
                try:
                    use("SELECT 1")
                except ReadWindowError:
                    refused.append(True)

        t = threading.Thread(target=elsewhere)
        t.start()
        t.join(5)
        assert refused == [True, True, True]  # all three, while the block is still open
        assert window.query_tuples("SELECT 1, 'a'") == [(1, "a")]
    for use in (window.query, window.query_one, window.query_tuples):
        with pytest.raises(ReadWindowError, match="its own"):
            use("SELECT 1")
