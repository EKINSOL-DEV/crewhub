"""CL-878: the shared SQLite connection is private to `Database`, and its two doors hold the lock.

`reading()` gives a `ReadTx` (no connection, no cursor; dead after its block and unusable from
another thread); `exclusive(reason)` is the one named door to the raw connection. A module outside
`db/` that names `_shared_conn` fails the scan below, with no list of exceptions: `tests/raw_conn.py`
is the only file of the tests that may (a second thread must meet the plugin authorizer)."""

import ast
import copy
import pickle
import threading
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadWindowError

API = Path(__file__).resolve().parent.parent
NAME = "_shared_conn"
_REFLECT = {"getattr", "setattr", "hasattr", "delattr"}
_OWN = {"self", "tx", "_tx"}  # a class's own handle and a write transaction's (`Tx.conn`)
_ALLOWED = {"tests/raw_conn.py", "tests/test_database_door.py"}


def _receiver(text: str, at: int) -> str:
    """The whole identifier just before `at` (a name that merely ENDS in `tx` is not `tx`)."""
    start = at
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        start -= 1
    return text[start:at]


def _may_name(text: str, alias: bool) -> bool:
    if NAME in text:
        return True
    if not alias:
        return False
    # an own handle (`self.conn`, `tx.conn`, `self._tx.conn`) is not the alias: skip those matches
    # (plain `find`: a regex over every file is the slow part)
    for quote in ("'conn'", '"conn"'):
        if quote in text:
            return True
    at = text.find(".conn")
    while at != -1:
        after = text[at + 5 : at + 6]
        if not (after.isalnum() or after == "_") and _receiver(text, at) not in _OWN:
            return True
        at = text.find(".conn", at + 5)
    return False


def violations(text: str, *, alias: bool) -> list[str]:
    """What names the shared connection in `text`: `_shared_conn` in any spelling (a name, an
    attribute, a constant string), and, when `alias`, `.conn` of anything but the own handles."""
    if not _may_name(text, alias):
        return []
    out: list[str] = []
    for n in ast.walk(ast.parse(text)):
        if (
            (isinstance(n, ast.Attribute) and n.attr == NAME)
            or (isinstance(n, ast.Name) and n.id == NAME)
            or (isinstance(n, ast.Constant) and n.value == NAME)
        ):
            out.append(f"line {n.lineno}: {NAME}")
        elif alias and isinstance(n, ast.Attribute) and n.attr == "conn":
            v = n.value
            own = (isinstance(v, ast.Name) and v.id in _OWN) or (
                isinstance(v, ast.Attribute) and v.attr in _OWN
            )
            if not own:
                out.append(f"line {n.lineno}: .conn")
        elif (
            alias
            and isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id in _REFLECT
            and len(n.args) > 1
            and isinstance(n.args[1], ast.Constant)
            and n.args[1].value == "conn"
        ):
            out.append(f"line {n.lineno}: getattr conn")
    return out


def test_the_guard_sees_every_spelling_and_leaves_the_own_handles_alone() -> None:
    for bad in (
        "db._shared_conn.execute('x')",
        "getattr(db, '_shared_conn')",
        "vars(db)['_shared_conn']",
        "db.conn.execute('x')",
        "getattr(db, 'conn')",
        "state.db.conn",
        "def f(ctx):\n    with ctx.lock:\n        return ctx.conn",
        "return ctx.conn",
    ):
        assert violations(bad, alias=True), bad
    assert not violations("db.conn", alias=False)  # (the tests keep the alias until the last slice)
    for fine in ("tx.conn.in_transaction", "self._tx.conn", "self.conn", "conn = 1"):
        assert not violations(fine, alias=True), fine


def test_no_module_outside_the_database_package_names_the_shared_connection() -> None:
    src = API / "src" / "crewhub_loops"
    found = [
        f"{p.relative_to(API)} {v}"
        for p in src.rglob("*.py")
        if p.relative_to(src).parts[0] != "db"
        for v in violations(p.read_text(encoding="utf-8"), alias=True)
    ]
    found += [
        f"{p.relative_to(API)} {v}"
        for p in (API / "tests").rglob("*.py")
        if p.relative_to(API).as_posix() not in _ALLOWED
        for v in violations(p.read_text(encoding="utf-8"), alias=False)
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
    kept: list[object] = []
    with pytest.raises(RuntimeError, match="boom"):
        with db.reading() as window:
            kept.append(window)
            raise RuntimeError("boom")
    assert not _held_elsewhere(db)  # the lock let go, and the window is dead
    with pytest.raises(ReadWindowError):
        kept[0].query("SELECT 1")  # type: ignore[attr-defined]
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


def test_a_read_window_cannot_be_copied_to_outlive_its_block() -> None:
    db = Database(":memory:")
    with db.reading() as window:
        for make in (copy.copy, copy.deepcopy, pickle.dumps):
            with pytest.raises(TypeError, match="not copied"):
                make(window)
