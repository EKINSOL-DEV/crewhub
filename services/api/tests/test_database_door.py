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
from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadWindowError

API = Path(__file__).resolve().parent.parent
NAME = "_shared_conn"
_REFLECT = {"getattr", "setattr", "hasattr", "delattr"}
_OWN = {"self", "tx"}  # the WHOLE receiver of an own handle: a class's `self`, a transaction's `tx`
_ALLOWED = {"tests/raw_conn.py", "tests/test_database_door.py"}
CONTEXT = "src/crewhub_loops/plugins/context.py"
# `self._tx.conn` (the plugin write window holds a `Tx`): only these reviewed sites, pinned by the
# text of the statement (its test for an if/while): (file, function, text)
_SELF_TX = {
    (CONTEXT, "_window", "self._dead or not self._tx.conn.in_transaction"),
    (CONTEXT, "_window", "not self._tx.conn.in_transaction"),
}


def _receiver(text: str, at: int) -> tuple[str, str]:
    """The whole identifier just before `at`, and the character before it."""
    start = at
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        start -= 1
    return text[start:at], text[start - 1 : start]


def _may_name(text: str) -> bool:
    if NAME in text:
        return True
    if ".conn" not in text and "conn'" not in text and 'conn"' not in text:
        return False  # (the usual file: one substring test each)
    # plain `find`, not a regex: a regex over every file is the slow part; `self.conn` and `tx.conn`
    # are the own handles, every other receiver (`self._tx.conn` included) goes to the real check
    for quote in ("'conn'", '"conn"'):
        if quote in text:
            return True
    at = text.find(".conn")
    while at != -1:
        after = text[at + 5 : at + 6]
        if not (after.isalnum() or after == "_"):
            name, before = _receiver(text, at)
            if name not in _OWN or before == ".":
                return True
        at = text.find(".conn", at + 5)
    return False


def _site_text(stmt: ast.AST | None) -> str:
    """The text of the statement a site is in (for a compound one, its header)."""
    if isinstance(stmt, ast.If | ast.While):
        return ast.unparse(stmt.test)
    if isinstance(stmt, ast.For | ast.AsyncFor):
        return ast.unparse(stmt.iter)
    if isinstance(stmt, ast.With | ast.AsyncWith):
        return "; ".join(ast.unparse(i) for i in stmt.items)
    return "" if stmt is None else ast.unparse(stmt)


def _nodes(tree: ast.AST) -> Iterator[tuple[ast.AST, str, ast.AST | None]]:
    """Every node with the function it is in and the innermost statement around it."""

    def go(
        node: ast.AST, fn: str, stmt: ast.AST | None
    ) -> Iterator[tuple[ast.AST, str, ast.AST | None]]:
        for child in ast.iter_child_nodes(node):
            f = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else fn
            s = child if isinstance(child, ast.stmt) else stmt
            yield child, f, s
            yield from go(child, f, s)

    yield from go(tree, "<module>", None)


def violations(text: str, rel: str = "") -> list[str]:
    """What names the shared connection in `text` (a module outside `db/`): `_shared_conn` in any
    spelling (a name, an attribute, a constant string), and `.conn` of anything but an own handle
    (the whole receiver `self` or `tx`, or a reviewed `self._tx.conn` site of `_SELF_TX`)."""
    if not _may_name(text):
        return []
    out: list[str] = []
    for n, fn, stmt in _nodes(ast.parse(text)):
        if (
            (isinstance(n, ast.Attribute) and n.attr == NAME)
            or (isinstance(n, ast.Name) and n.id == NAME)
            or (isinstance(n, ast.Constant) and n.value == NAME)
        ):
            out.append(f"line {n.lineno}: {NAME}")
        elif isinstance(n, ast.Attribute) and n.attr == "conn":
            v = n.value
            own = isinstance(v, ast.Name) and v.id in _OWN
            own = own or (
                isinstance(v, ast.Attribute)
                and v.attr == "_tx"
                and isinstance(v.value, ast.Name)
                and v.value.id == "self"
                and (rel, fn, _site_text(stmt)) in _SELF_TX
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


def test_the_guard_sees_every_spelling_and_leaves_only_the_own_handles_alone() -> None:
    for bad in (
        "db._shared_conn.execute('x')",
        "getattr(db, '_shared_conn')",
        "vars(db)['_shared_conn']",
        "db.conn.execute('x')",
        "getattr(db, 'conn')",
        "state.db.conn",
        "def f(ctx):\n    with ctx.lock:\n        return ctx.conn",
        "return ctx.conn",
        "self._tx.conn.execute('x')",  # an unreviewed site: the old scan refused it too
        "other.tx.conn",
        "self.tx.conn",
        "self._db.conn",
    ):
        assert violations(bad), bad
    for fine in ("tx.conn.in_transaction", "self.conn", "conn = 1"):
        assert not violations(fine), fine
    # the reviewed sites of the plugin write window: that file, that function, that text only
    window = (
        "class W:\n    def _window(self):\n        if not self._tx.conn.in_transaction:\n"
        "            pass\n"
    )
    assert not violations(window, CONTEXT)
    assert violations(window, "src/crewhub_loops/other.py")
    assert violations(window.replace("_window", "other"), CONTEXT)
    assert violations(window.replace("not self", "self"), CONTEXT)


# Inside `db/` ONLY these methods of `Database` may name `_shared_conn` at all, each as
# `self._shared_conn` and under `with self.lock:`, except the pinned unlocked statements below.
CONNECTION = "db/connection.py"
REVIEWED = {
    (CONNECTION, "Database", "__init__"): "builds it: no other thread has the object yet",
    (CONNECTION, "Database", "close"): "closes it under the lock",
    (CONNECTION, "Database", "pragma"): "one PRAGMA read under the lock",
    (CONNECTION, "Database", "reading"): "HANDS OUT a ReadTx (no connection) for one block, under the lock",
    (CONNECTION, "Database", "exclusive"): "HANDS OUT the raw handle for one block, under the lock: the named door",
    (CONNECTION, "Database", "authorizer_open"): "only the id() of the object: no statement",
    (CONNECTION, "Database", "owns"): "an identity comparison: no statement",
    (CONNECTION, "Database", "authorizing"): "an alias taken just before `with self.lock:`; its uses are inside",
    (CONNECTION, "Database", "query"): "a read under the lock",
    (CONNECTION, "Database", "query_one"): "a read under the lock",
    (CONNECTION, "Database", "write"): "HANDS OUT the raw handle for one transaction, under the lock",
}  # fmt: skip
# the statements of the reviewed methods that are NOT under the lock, pinned by their text (each
# one matches exactly one site; a changed, grown or stale entry fails)
UNLOCKED = {
    (CONNECTION, "Database", "__init__"): [
        "self._shared_conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=busy_timeout_ms / 1000)",
        "self._shared_conn.row_factory = sqlite3.Row",
        "self._shared_conn.execute(f'PRAGMA busy_timeout = {int(busy_timeout_ms)}')",
        "self._shared_conn.execute('PRAGMA foreign_keys = ON')",
        "check_opened(self._shared_conn)",
        "self._shared_conn.close()",
        "_retry_locked(lambda: self._shared_conn.execute('PRAGMA journal_mode = WAL'), 20)",
        "self._shared_conn.execute('PRAGMA synchronous = NORMAL')",
    ],
    (CONNECTION, "Database", "authorizer_open"): ["return id(self._shared_conn) in _AUTHORIZED"],
    (CONNECTION, "Database", "owns"): ["return conn is self._shared_conn"],
    (CONNECTION, "Database", "authorizing"): ["conn = self._shared_conn"],
}  # fmt: skip


def db_violations(text: str, rel: str) -> tuple[list[str], list[tuple[str, str, str, str]]]:
    """(the problems, the unlocked statements) of one module of `db/`: `_shared_conn` named by a
    plain name or a string, or on anything but `self`, or by a method that is not reviewed (another
    class, a module function, a module of a nested folder), or outside `with self.lock:` (a nested
    function runs later, so it starts outside the lock)."""
    problems: list[str] = []
    unlocked: list[tuple[str, str, str, str]] = []

    def is_lock(item: ast.withitem) -> bool:
        e = item.context_expr
        return (
            isinstance(e, ast.Attribute)
            and e.attr == "lock"
            and isinstance(e.value, ast.Name)
            and e.value.id == "self"
        )

    def go(node: ast.AST, cls: str, method: str, locked: bool, stmt: ast.AST | None) -> None:
        for child in ast.iter_child_nodes(node):
            c, m, lk = cls, method, locked
            s = child if isinstance(child, ast.stmt) else stmt
            if isinstance(child, ast.ClassDef):
                c, m, lk = child.name, "", False
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                if isinstance(node, ast.ClassDef):
                    m = child.name  # a method
                lk = False  # any function body starts outside the lock
            if (
                (isinstance(child, ast.Attribute) and child.attr == NAME)
                or (isinstance(child, ast.Name) and child.id == NAME)
                or (isinstance(child, ast.Constant) and child.value == NAME)
            ):
                where, key = f"{rel}:{child.lineno}", (rel, c, m)
                if not isinstance(child, ast.Attribute):
                    problems.append(f"{where}: {NAME} as a name or a string")
                elif not (isinstance(child.value, ast.Name) and child.value.id == "self"):
                    problems.append(f"{where}: {NAME} of something but self")
                elif key not in REVIEWED:
                    problems.append(f"{where}: {NAME} in {c or '-'}.{m or '-'}, not reviewed")
                elif not lk:
                    unlocked.append((*key, _site_text(s)))
            if isinstance(child, ast.With | ast.AsyncWith) and any(is_lock(i) for i in child.items):
                for item in child.items:
                    go(item, c, m, lk, s)
                for st in child.body:
                    go(ast.Module(body=[st], type_ignores=[]), c, m, True, st)
            else:
                go(child, c, m, lk, s)

    go(ast.parse(text), "", "", False, None)
    return problems, unlocked


def _pinned() -> set[tuple[str, str, str, str]]:
    return {(*key, text) for key, texts in UNLOCKED.items() for text in texts}


def _refused(text: str, rel: str = CONNECTION) -> bool:
    problems, unlocked = db_violations(text, rel)
    return bool(problems) or any(site not in _pinned() for site in unlocked)


def test_inside_db_only_reviewed_methods_name_the_shared_connection_under_the_lock() -> None:
    problems: list[str] = []
    unlocked: list[tuple[str, str, str, str]] = []
    base = API / "src" / "crewhub_loops"
    for p in sorted((base / "db").rglob("*.py")):  # a nested folder of db/ is read too
        got = db_violations(p.read_text(encoding="utf-8"), p.relative_to(base).as_posix())
        problems += got[0]
        unlocked += got[1]
    assert not problems, problems
    assert sorted(unlocked) == sorted(_pinned())  # a changed, grown or stale statement fails
    assert set(UNLOCKED) <= set(REVIEWED)


def test_the_guard_of_the_lock_refuses_the_ways_a_handle_can_get_out() -> None:
    def method(name: str, body: str, cls: str = "Database") -> str:
        lines = "".join(f"        {line}\n" for line in body.splitlines())
        return f"class {cls}:\n    def {name}(self, other):\n{lines}"

    escapes = {  # none of these methods is a reviewed one
        "a cursor returned after the lock": "with self.lock:\n    cursor = self._shared_conn.cursor()\nreturn cursor.execute('x')",
        "a chained alias": "with self.lock:\n    c = self._shared_conn\n    alias = c\nreturn alias.execute('x')",
        "a closure": "with self.lock:\n    c = self._shared_conn\n    def later():\n        return c.execute('x')\nreturn later()",
        "a keyword argument": "with self.lock:\n    return Tx(conn=self._shared_conn)",
        "a lambda": "return lambda: self._shared_conn.execute('x')",
        "a bound method": "with self.lock:\n    return self._shared_conn.execute",
    }  # fmt: skip
    for what, body in escapes.items():
        assert _refused(method("sneaky", body)), what
    inside = "with self.lock:\n    return self._shared_conn.execute('x')"
    assert not _refused(method("query", inside))  # a reviewed method under the lock is fine
    for what, body in {
        "another object's connection under this lock": "with self.lock:\n    return other._shared_conn.execute('x')",
        "getattr with the string": "with self.lock:\n    return getattr(self, '_shared_conn')",
        "vars with the string": "with self.lock:\n    return vars(self)['_shared_conn']",
        "a bare name": "return _shared_conn",
        "no lock": "return self._shared_conn.execute('x')",
        "a closure in the lock": "with self.lock:\n    def later():\n        return self._shared_conn",
        "another lock": "with other.lock:\n    return self._shared_conn.execute('x')",
    }.items():  # fmt: skip
        assert _refused(method("query", body)), what
    assert _refused(method("query", inside), "db/sub/x.py")  # a nested folder of db/
    assert _refused(method("query", inside, "Other"))  # another class
    assert _refused("def f(db):\n    return db._shared_conn\n")  # a module function
    # a pinned statement of a reviewed method, changed, is not the reviewed one any more
    assert not _refused(method("owns", "return conn is self._shared_conn"))
    assert _refused(method("owns", "return self._shared_conn.execute('x')"))
    assert _refused(
        method("owns", "return conn is self._shared_conn or self._shared_conn.execute('x')")
    )


def test_no_module_outside_the_database_package_names_the_shared_connection() -> None:
    db_dir = str(API / "src" / "crewhub_loops" / "db") + "/"
    found = []
    for root in (API / "src", API / "tests"):
        for p in root.rglob("*.py"):
            path = str(p)
            if path.startswith(db_dir):
                continue  # the inside of `db/` has its own rule above
            text = p.read_text(encoding="utf-8")
            if not _may_name(text):  # (cheap first: almost no file names it)
                continue
            rel = p.relative_to(API).as_posix()
            if rel not in _ALLOWED:
                found += [f"{rel} {v}" for v in violations(text, rel)]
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
