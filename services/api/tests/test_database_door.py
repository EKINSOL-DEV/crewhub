"""CL-878: the shared SQLite connection is private to `Database`, and its two doors hold the lock.

`reading()` gives a `ReadTx` (no connection, no cursor; dead after its block and unusable from
another thread); `exclusive(reason)` is the one named door to the raw connection. A module outside
`db/` that names `_shared_conn` or takes `.conn` of anything but an own handle fails the scan below
(source and tests alike), with no list of exceptions: `tests/raw_conn.py` is the only file of the
tests that may name `_shared_conn` (a second thread must meet the plugin authorizer)."""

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


def _may_name(text: str) -> bool:
    if NAME in text:
        return True
    # an own handle (`self.conn`, `tx.conn`, `self._tx.conn`) is not the shared connection: skip those matches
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


def violations(text: str) -> list[str]:
    """What names the shared connection in `text`: `_shared_conn` in any spelling (a name, an
    attribute, a constant string), and `.conn` of anything but the own handles."""
    if not _may_name(text):
        return []
    out: list[str] = []
    for n in ast.walk(ast.parse(text)):
        if (
            (isinstance(n, ast.Attribute) and n.attr == NAME)
            or (isinstance(n, ast.Name) and n.id == NAME)
            or (isinstance(n, ast.Constant) and n.value == NAME)
        ):
            out.append(f"line {n.lineno}: {NAME}")
        elif isinstance(n, ast.Attribute) and n.attr == "conn":
            v = n.value
            own = (isinstance(v, ast.Name) and v.id in _OWN) or (
                isinstance(v, ast.Attribute) and v.attr in _OWN
            )
            if not own:
                out.append(f"line {n.lineno}: .conn")
        elif (
            isinstance(n, ast.Call)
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
        assert violations(bad), bad
    for fine in ("tx.conn.in_transaction", "self._tx.conn", "self.conn", "conn = 1"):
        assert not violations(fine), fine


# Inside `db/` every use of `_shared_conn` sits lexically in a `with self.lock:` block, except these
# reviewed sites: (file, function) -> (how many sites, why no other thread can be in the connection).
# An entry that does not match EXACTLY that many sites fails (a stale or a grown entry).
UNLOCKED = {
    ("connection.py", "__init__"): (
        8,
        "the object is being built: no other thread has it yet (and a failed open closes it)",
    ),
    ("connection.py", "authorizer_open"): (1, "only the id() of the object: no statement"),
    ("connection.py", "owns"): (1, "an identity comparison: no statement"),
    ("connection.py", "authorizing"): (
        1,
        "a local alias taken just before the `with self.lock:`; every use of it is inside",
    ),
}


def unlocked_uses(text: str) -> list[str]:
    """The functions that name `_shared_conn` outside a `with self.lock:` block (one entry per site),
    and a name made from it (`c = self._shared_conn`) used outside such a block. A function defined
    inside a lock block runs later, so its body starts outside the lock."""
    out: list[str] = []

    def names_made_from_it(fn: ast.AST) -> set[str]:
        made: set[str] = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign | ast.AnnAssign) and n.value is not None:
                v = (
                    n.value
                )  # the connection itself, or an object built from it (not a result of it)
                parts = [v, *v.args] if isinstance(v, ast.Call) else [v]
                if any(isinstance(x, ast.Attribute) and x.attr == NAME for x in parts):
                    targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                    made |= {t.id for t in targets if isinstance(t, ast.Name)}
        return made

    def is_lock(item: ast.withitem) -> bool:
        e = item.context_expr
        return (
            isinstance(e, ast.Attribute)
            and e.attr == "lock"
            and isinstance(e.value, ast.Name)
            and e.value.id == "self"
        )

    def walk(node: ast.AST, fn: str, locked: bool, made: frozenset[str] = frozenset()) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                walk(child, child.name, False, frozenset(names_made_from_it(child)))
            elif isinstance(child, ast.With | ast.AsyncWith):
                held = locked or any(is_lock(i) for i in child.items)
                for item in child.items:  # the lock expression itself is outside what it guards
                    walk(item, fn, locked, made)
                for stmt in child.body:
                    walk(ast.Module(body=[stmt], type_ignores=[]), fn, held, made)
            else:
                if (isinstance(child, ast.Attribute) and child.attr == NAME) and not locked:
                    out.append(fn)
                elif (
                    isinstance(child, ast.Name)
                    and isinstance(child.ctx, ast.Load)
                    and child.id in made
                    and not locked
                ):
                    out.append(fn)  # a name made from the connection, used outside the lock
                walk(child, fn, locked, made)

    walk(ast.parse(text), "<module>", False)
    return out


def test_the_guard_of_the_lock_sees_a_use_outside_it_and_a_stale_entry() -> None:
    assert unlocked_uses("class D:\n    def f(self):\n        return self._shared_conn\n") == ["f"]
    inside = "class D:\n    def f(self):\n        with self.lock:\n            return self._shared_conn\n"
    assert unlocked_uses(inside) == []
    later = (
        "class D:\n    def f(self):\n        with self.lock:\n"
        "            def g():\n                return self._shared_conn\n"
    )
    assert unlocked_uses(later) == ["g"]  # a function defined in the block runs outside it
    kept = (
        "class D:\n    def f(self):\n        with self.lock:\n            c = self._shared_conn\n"
        "        return c.execute('x')\n"
    )
    assert unlocked_uses(kept) == ["f"]  # a name made inside the lock and used after the block
    used_inside = (
        "class D:\n    def f(self):\n        with self.lock:\n            c = self._shared_conn\n"
        "            return c.execute('x')\n"
    )
    assert unlocked_uses(used_inside) == []


def test_every_use_of_the_shared_connection_in_db_sits_inside_the_lock_or_is_reviewed() -> None:
    found: dict[tuple[str, str], int] = {}
    for p in sorted((API / "src" / "crewhub_loops" / "db").glob("*.py")):
        for fn in unlocked_uses(p.read_text(encoding="utf-8")):
            found[(p.name, fn)] = found.get((p.name, fn), 0) + 1
    assert found == {key: count for key, (count, _why) in UNLOCKED.items()}


def test_no_module_outside_the_database_package_names_the_shared_connection() -> None:
    src = API / "src" / "crewhub_loops"
    found = [
        f"{p.relative_to(API)} {v}"
        for p in src.rglob("*.py")
        if p.relative_to(src).parts[0] != "db"
        for v in violations(p.read_text(encoding="utf-8"))
    ]
    found += [
        f"{p.relative_to(API)} {v}"
        for p in (API / "tests").rglob("*.py")
        if p.relative_to(API).as_posix() not in _ALLOWED
        for v in violations(p.read_text(encoding="utf-8"))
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
