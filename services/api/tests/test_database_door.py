"""CL-878: the shared SQLite connection is private to `Database`, and its two doors hold the lock.

`reading()` gives a `ReadTx` (no connection, no cursor; dead after its block and unusable from
another thread); `exclusive(reason)` is the one named door to the raw connection. A module outside
`db/` that names `_shared_conn` or takes `.conn` of anything but an own handle fails the scan below
(source and tests alike), with no list of exceptions: `tests/raw_conn.py` is the only file of the
tests that may name `_shared_conn` (a second thread must meet the plugin authorizer)."""

import ast
import copy
import json
import pickle
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadWindowError
from db_fingerprint import PINS, compare, explain, fingerprints, read_sources
from repo_files import files_in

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
# `self._shared_conn`, and EVERY statement of them that names it is pinned below (text and lock).
CONNECTION = "db/connection.py"
REVIEWED = {
    (CONNECTION, "Database", "__init__"): "builds it: no other thread has the object yet",
    (CONNECTION, "Database", "close"): "closes it under the lock",
    (CONNECTION, "Database", "pragma"): "one PRAGMA read under the lock",
    (CONNECTION, "Database", "reading"): "HANDS OUT a ReadTx (no connection) for one block, under the lock",
    (CONNECTION, "Database", "exclusive"): "HANDS OUT the raw handle for one block, under the lock: the named door",
    (CONNECTION, "Database", "authorizer_open"): "only the id() of the object: no statement",
    (CONNECTION, "Database", "hold_for_exit"): "asks if a write is open and keeps the lock for the exit: hands nothing out",
    (CONNECTION, "Database", "lock_held"): "asks the lock's owner only: hands nothing out",
    (CONNECTION, "Database", "owns"): "an identity comparison: no statement",
    (CONNECTION, "Database", "authorizing"): "an alias taken just before `with self.lock:`; its uses are inside",
    (CONNECTION, "Database", "query"): "a read under the lock",
    (CONNECTION, "Database", "query_one"): "a read under the lock",
    (CONNECTION, "Database", "write"): "HANDS OUT the raw handle for one transaction, under the lock",
}  # fmt: skip
# EVERY statement of a reviewed method that names the connection or a name bound from it (what
# `db_violations` lists), pinned IN ORDER by its exact text and by the number of the `with self.lock:`
# block it sits in (0: none), so a statement moved into another block or past another one fails.
# A statement that is moved, changed, added or removed fails, so a handle cannot get out of a
# reviewed method (a cursor fetched after the lock, an alias used after it) unseen. Each entry
# matches exactly one site of `db/connection.py`.
PINNED = {  # (class, method) -> [(number of the `with self.lock` block, statement text)], IN ORDER
    ("Database", "__init__"): [
        (0, "self._shared_conn = sqlite3.connect(f'{Path(self.path).resolve().as_uri()}?mode=rw' if must_exist else self.path, check_same_thread=False, isolation_level=None, timeout=busy_timeout_ms / 1000, **{'uri': True} if must_exist else {})"),
        (0, 'self._shared_conn.row_factory = sqlite3.Row'),
        (0, "self._shared_conn.execute(f'PRAGMA busy_timeout = {int(busy_timeout_ms)}')"),
        (0, "self._shared_conn.execute('PRAGMA foreign_keys = ON')"),
        (0, "self._shared_conn.execute('PRAGMA secure_delete = ON')"),
        (0, "self._shared_conn.execute('PRAGMA temp.journal_mode = MEMORY')"),
        (0, "self._shared_conn.execute('PRAGMA temp.cache_size = 8000')"),
        (0, "self._shared_conn.execute('PRAGMA temp.max_page_count = 4000')"),
        (0, 'check_opened(self._shared_conn)'),
        (0, 'self._shared_conn.close()'),
        (0, "_retry_locked(lambda: self._shared_conn.execute('PRAGMA journal_mode = WAL'), 20)"),
        (0, "self._shared_conn.execute('PRAGMA synchronous = NORMAL')"),
    ],
    ("Database", "close"): [
        (1, 'self._shared_conn.close()'),
    ],
    ("Database", "hold_for_exit"): [
        (0, 'writing = not self.closed and self._shared_conn.in_transaction'),
        (0, 'writing'),
        (0, 'return not writing'),
    ],
    ("Database", "pragma"): [
        (1, "row = self._shared_conn.execute(f'PRAGMA {name}').fetchone()"),
        (0, 'return row[0]'),
    ],
    ("Database", "reading"): [
        (1, 'window = ReadTx(self._shared_conn)'),
        (1, 'yield window'),
        (1, 'window._end()'),
    ],
    ("Database", "exclusive"): [
        (1, 'yield self._shared_conn'),
    ],
    ("Database", "authorizer_open"): [
        (0, 'return id(self._shared_conn) in _AUTHORIZED'),
    ],
    ("Database", "owns"): [
        (0, 'return conn is self._shared_conn'),
    ],
    ("Database", "authorizing"): [
        (0, 'conn = self._shared_conn'),
        (1, 'id(conn) in _AUTHORIZED'),
        (1, '_AUTHORIZED.add(id(conn))'),
        (1, 'conn.set_authorizer(judge)'),
        (1, 'conn.set_authorizer(None)'),
        (1, '_AUTHORIZED.discard(id(conn))'),
    ],
    ("Database", "query"): [
        (1, 'return self._shared_conn.execute(sql, params).fetchall()'),
    ],
    ("Database", "query_one"): [
        (1, 'row: sqlite3.Row | None = self._shared_conn.execute(sql, params).fetchone()'),
        (0, 'return row'),
    ],
    ("Database", "write"): [
        (1, "_retry_locked(lambda: self._shared_conn.execute('BEGIN IMMEDIATE'), 3)"),
        (1, 'asker.begin(self._shared_conn)'),
        (1, 'state = None if pending is None else pending.begin(self._shared_conn)'),
        (1, 'yield self._shared_conn'),
        (1, 'pending.finish(self._shared_conn, state)'),
        (1, 'guard(self._shared_conn)'),
        (1, "self._shared_conn.execute('COMMIT')"),
        (1, 'fault_record.is_full(exc) and (not self._shared_conn.in_transaction)'),
        (1, 'asker.saved(self._shared_conn)'),
        (1, 'self._shared_conn.in_transaction'),
        (1, "self._shared_conn.execute('ROLLBACK')"),
        (1, 'self._shared_conn.in_transaction'),
        (1, "self._shared_conn.execute('ROLLBACK')"),
    ],
}  # fmt: skip


_DOORS = {
    NAME,
    "exclusive",
    "write",
    "reading",
    "authorizing",
    "lock",
}  # the connection and every lock door


def _is_door(x: ast.AST) -> bool:
    """A name or attribute of a door, or the string of one (`getattr(self, "exclusive")`)."""
    return (isinstance(x, ast.Attribute) and x.attr in _DOORS) or (
        isinstance(x, ast.Constant) and isinstance(x.value, str) and x.value in _DOORS
    )


def _names_bound_from_it(fn: ast.AST) -> set[str]:
    """The names a method binds from a door, to a fixed point: `c = self._shared_conn`, `w = ReadTx(...)`,
    `alias = c`, `cursor = c.cursor()`, and the `as` name of a `with` whose manager IS a door call
    (a door anywhere else is refused by `door_misuse`). A statement that uses one is as pinned as one
    that names the connection."""
    names: set[str] = set()

    def carries(v: ast.AST) -> bool:
        return any(
            (isinstance(x, ast.Attribute) and x.attr == NAME)
            or (isinstance(x, ast.Name) and x.id in names)
            for x in ast.walk(v)
        )

    for n in ast.walk(fn):
        if isinstance(n, ast.With | ast.AsyncWith):
            for item in n.items:
                door = item.context_expr
                if (
                    isinstance(door, ast.Call)
                    and isinstance(door.func, ast.Attribute)
                    and door.func.attr in _DOORS
                    and isinstance(item.optional_vars, ast.Name)
                ):
                    names.add(item.optional_vars.id)

    grown = True
    while grown:
        grown = False
        for n in ast.walk(fn):
            if (
                isinstance(n, ast.Assign | ast.AnnAssign)
                and n.value is not None
                and carries(n.value)
            ):
                for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    if isinstance(t, ast.Name) and t.id not in names:
                        names.add(t.id)
                        grown = True
    return names


def door_misuse(text: str, rel: str) -> list[str]:
    """STRUCTURAL: inside `db/` a door (`lock`, `exclusive`, `write`, `reading`, `authorizing`, any
    receiver) may appear ONLY as the direct manager of a `with` (`with self.lock:`, `with
    self.exclusive(..) as c:`). An argument, an assignment, a return, a lambda, a comprehension, a
    module function, a bare name or a string naming one is refused, so a lock-holding handle cannot be
    made anywhere but in a `with` that a reviewed method pins. Three uses of the real file are named:
    the creation of the lock in `__init__`, the owner test of `lock_held`, and the two calls of
    `hold_for_exit`, which keeps the lock until the process is gone (CL-917)."""
    tree = ast.parse(text)
    allowed: set[int] = set()
    parent: dict[int, ast.AST] = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parent[id(c)] = n
        if isinstance(n, ast.With | ast.AsyncWith):
            for item in n.items:
                e = item.context_expr
                if isinstance(e, ast.Attribute):
                    allowed.add(id(e))
                elif isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute):
                    allowed.add(id(e.func))

    def method_of(n: ast.AST) -> tuple[str, str]:
        cls = fn = ""
        while id(n) in parent:
            n = parent[id(n)]
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                fn = n.name
            elif isinstance(n, ast.ClassDef):
                cls = n.name
                break
        return cls, fn

    def named_use(n: ast.AST) -> bool:  # the three uses of the real file
        if not (isinstance(n, ast.Attribute) and n.attr == "lock"):
            return False
        up = parent.get(id(n))
        where = method_of(n)
        if rel == CONNECTION and where == ("Database", "__init__"):  # that exact assignment
            return (
                isinstance(up, ast.Assign)
                and up.targets == [n]
                and ast.unparse(up)
                == "self.lock = _DatabaseLock(threading.RLock(), self._write_block)"
            )
        call = parent.get(id(up)) if isinstance(up, ast.Attribute) else None
        said = ast.unparse(call) if isinstance(call, ast.Call) else ""
        if rel == CONNECTION and where == ("Database", "lock_held"):  # that exact call
            return said == "self.lock._is_owned()"
        if rel == CONNECTION and where == ("Database", "hold_for_exit"):  # those exact two
            return said in ("self.lock.acquire(timeout=max(0.0, timeout))", "self.lock.release()")
        return False

    found: list[str] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.With | ast.AsyncWith):  # what a door's `as` binds is a plain name
            for item in n.items:
                e = item.context_expr
                called = isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute)
                is_door = (called and e.func.attr in _DOORS) or (  # type: ignore[union-attr]
                    isinstance(e, ast.Attribute) and e.attr in _DOORS
                )
                if is_door and item.optional_vars and not isinstance(item.optional_vars, ast.Name):
                    found.append(f"{rel}:{n.lineno}: a door's `as` is not a plain name")
        door = (
            (isinstance(n, ast.Attribute) and n.attr in _DOORS and n.attr != NAME)
            or (isinstance(n, ast.Name) and n.id in _DOORS and n.id != NAME)
            or (isinstance(n, ast.Constant) and n.value in _DOORS and n.value != NAME)
        )
        if door and id(n) not in allowed and not named_use(n):
            found.append(f"{rel}:{n.lineno}: a lock door outside the manager of a `with`")
    return found


READING = "db/reading.py"
# Every statement of `db/reading.py` that names the read window's connection or a name bound from it, IN ORDER:
# nothing lazy leaves a method (a cursor, an iterator) because each result is consumed in its statement.
READ_PINNED = [
    ('ReadTx.__init__', 'self.__conn: sqlite3.Connection | None = conn'),
    ('ReadTx._end', 'self.__conn = None'),
    ('ReadTx.__use', 'conn = self.__conn'),
    ('ReadTx.__use', 'conn is None'),
    ('ReadTx.__use', 'return conn'),
    ('ReadTx.query', 'return self.__use().execute(sql, params).fetchall()'),
    ('ReadTx.query_one', 'row: sqlite3.Row | None = self.__use().execute(sql, params).fetchone()'),
    ('ReadTx.query_one', 'return row'),
    ('ReadTx.query_tuples', 'cur = self.__use().cursor()'),
    ('ReadTx.query_tuples', 'cur.row_factory = None'),
    ('ReadTx.query_tuples', 'rows: list[tuple[Any, ...]] = cur.execute(sql, params).fetchall()'),
    ('ReadTx.query_tuples', 'cur.close()'),
    ('ReadTx.query_tuples', 'return rows'),
]  # fmt: skip


_LAZY = {"_ReadTx__use", "__use", "__conn", "_ReadTx__conn"}


def reading_sites(text: str) -> list[tuple[str, str]]:
    """`ReadTx` (db/reading.py): the statements IN SOURCE ORDER as (class.method, text). Every statement
    of any method of the module that names `__use` or `__conn`, or a name bound from either (a cursor),
    is listed, so nothing lazy (an iterator, a cursor, a generator) can leave a method unseen: every
    result is consumed in the statement that makes it, and each such statement is pinned."""

    def shallow(
        st: ast.AST,
    ) -> Iterator[ast.AST]:  # the nodes of a statement, not of its sub-statements
        stack = [st]
        while stack:
            n = stack.pop()
            yield n
            stack += [c for c in ast.iter_child_nodes(n) if not isinstance(c, ast.stmt)]

    sites: list[tuple[int, str, str]] = []
    for cls in ast.parse(text).body:
        for fn in ast.walk(cls):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            names: set[str] = set()
            grown = True
            while grown:
                grown = False
                for n in ast.walk(fn):
                    if isinstance(n, ast.Assign | ast.AnnAssign) and n.value is not None:
                        carries = any(
                            (isinstance(x, ast.Attribute) and x.attr in _LAZY)
                            or (isinstance(x, ast.Name) and x.id in names)
                            for x in ast.walk(n.value)
                        )
                        for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                            if carries and isinstance(t, ast.Name) and t.id not in names:
                                names.add(t.id)
                                grown = True
            where = f"{getattr(cls, 'name', '')}.{fn.name}"
            for st in ast.walk(fn):
                if (
                    isinstance(st, ast.stmt)
                    and st is not fn
                    and any(
                        (isinstance(x, ast.Attribute) and x.attr in _LAZY)
                        or (isinstance(x, ast.Name) and x.id in names)
                        for x in shallow(st)
                    )
                ):
                    sites.append((st.lineno, where, _site_text(st)))
    return [(w, t) for _n, w, t in sorted(set(sites))]


def touching(text: str, rel: str) -> set[tuple[str, str, str]]:
    """Every (file, class, method) of one module of `db/` that touches the connection or ANY lock
    door (`lock`, `exclusive`, `write`, `reading`, `authorizing`), whatever the receiver: a new
    method that does is not reviewed, so it fails until it is."""
    found: set[tuple[str, str, str]] = set()

    def visit(node: ast.AST, cls: str, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, child.name, "")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and not fn:
                if any(_is_door(x) for x in ast.walk(child)):
                    found.add((rel, cls, child.name))
            else:
                if _is_door(child) or (isinstance(child, ast.Name) and child.id == NAME):
                    found.add((rel, cls, fn))
                visit(child, cls, fn)

    visit(ast.parse(text), "", "")
    return found


def db_violations(text: str, rel: str) -> tuple[list[str], list[tuple[str, str, str, int, str]]]:
    """(the problems, the statements) of one module of `db/`. A problem: `_shared_conn` as a plain
    name or a string, or on anything but `self`, or in a method that is not reviewed (another class,
    a module function, a module of a nested folder). The statements, IN ORDER: EVERY statement of a
    reviewed method that names the connection or a name bound from it, as (file, class, method,
    the number of the `with self.lock` block it sits in (0: none, 1..: in order of the method), its
    text). A function nested in a lock starts outside it."""
    problems: list[str] = []
    sites: list[tuple[str, str, str, int, str]] = []
    seen: set[int] = set()
    blocks: dict[tuple[str, str], int] = {}

    def is_lock(item: ast.withitem) -> bool:
        e = item.context_expr
        return (
            isinstance(e, ast.Attribute)
            and e.attr == "lock"
            and isinstance(e.value, ast.Name)
            and e.value.id == "self"
        )

    def go(
        node: ast.AST,
        cls: str,
        method: str,
        block: int,
        stmt: ast.AST | None,
        names: frozenset[str],
    ) -> None:
        for child in ast.iter_child_nodes(node):
            c, m, bk, nm = cls, method, block, names
            s = child if isinstance(child, ast.stmt) else stmt
            if isinstance(child, ast.ClassDef):
                c, m, bk, nm = child.name, "", 0, frozenset()
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                if isinstance(node, ast.ClassDef):
                    m = child.name  # a method
                    nm = frozenset(_names_bound_from_it(child))
                bk = 0  # any function body starts outside the lock
            direct = (isinstance(child, ast.Attribute) and child.attr == NAME) or (
                isinstance(child, ast.Name) and child.id == NAME
            )
            named = direct or (isinstance(child, ast.Constant) and child.value == NAME)
            key = (rel, c, m)
            if named:
                where = f"{rel}:{child.lineno}"
                if not isinstance(child, ast.Attribute):
                    problems.append(f"{where}: {NAME} as a name or a string")
                elif not (isinstance(child.value, ast.Name) and child.value.id == "self"):
                    problems.append(f"{where}: {NAME} of something but self")
                elif key not in REVIEWED:
                    problems.append(f"{where}: {NAME} in {c or '-'}.{m or '-'}, not reviewed")
            alias = isinstance(child, ast.Name) and child.id in nm
            if (direct or alias) and s is not None and id(s) not in seen and key in REVIEWED:
                seen.add(id(s))
                sites.append((*key, bk, _site_text(s)))
            if isinstance(child, ast.With | ast.AsyncWith) and any(is_lock(i) for i in child.items):
                blocks[(c, m)] = blocks.get((c, m), 0) + 1
                inner = blocks[(c, m)]  # a block of its own, numbered in the method's order
                for item in child.items:
                    go(item, c, m, bk, s, nm)
                for st in child.body:
                    go(ast.Module(body=[st], type_ignores=[]), c, m, inner, st, nm)
            else:
                go(child, c, m, bk, s, nm)

    go(ast.parse(text), "", "", 0, None, frozenset())
    problems += door_misuse(text, rel)
    problems += [
        f"{k[0]}: {k[1] or '-'}.{k[2] or '-'} touches the connection or a lock door, not reviewed"
        for k in sorted(touching(text, rel))
        if k not in REVIEWED
    ]
    return problems, sites


def _pinned() -> list[tuple[str, str, str, int, str]]:
    return [
        (CONNECTION, cls, method, block, text)
        for (cls, method), items in PINNED.items()
        for block, text in items
    ]


def _refused(text: str, rel: str = CONNECTION) -> bool:
    problems, sites = db_violations(text, rel)
    return bool(problems) or sites != _pinned()  # in order, with the block numbers


def test_inside_db_only_reviewed_methods_name_the_shared_connection_as_pinned() -> None:
    problems: list[str] = []
    sites: list[tuple[str, str, str, bool, str]] = []
    base = API / "src" / "crewhub_loops"
    for p in sorted((base / "db").rglob("*.py")):  # a nested folder of db/ is read too
        got = db_violations(p.read_text(encoding="utf-8"), p.relative_to(base).as_posix())
        problems += got[0]
        sites += got[1]
    assert not problems, problems
    assert sites == _pinned()  # a moved, changed, grown or stale statement fails
    assert {(CONNECTION, c, m) for c, m in PINNED} <= set(REVIEWED)
    # the set of methods that touch the connection or a lock door EQUALS the reviewed list
    base = API / "src" / "crewhub_loops"
    touched = set().union(
        *(
            touching(p.read_text(encoding="utf-8"), p.relative_to(base).as_posix())
            for p in (base / "db").rglob("*.py")
        )
    )
    assert touched == set(REVIEWED)
    assert reading_sites((base / READING).read_text(encoding="utf-8")) == READ_PINNED


def test_only_hold_for_exit_may_take_the_lock_by_hand() -> None:
    take, give = "self.lock.acquire(timeout=max(0.0, timeout))", "self.lock.release()"

    def misused(call: str, method: str = "hold_for_exit", cls: str = "Database") -> bool:
        text = f"class {cls}:\n    def {method}(self, timeout):\n        {call}\n"
        return bool(door_misuse(text, CONNECTION))

    for call in (take, give):
        assert not misused(call)
        assert misused(call, method="query") and misused(call, cls="Other")
        assert door_misuse(f"def hold_for_exit(self, timeout):\n    {call}\n", CONNECTION)
        assert door_misuse(
            f"class Database:\n    def hold_for_exit(self, timeout):\n        {call}\n", READING
        )
    assert misused("self.lock.acquire()") and misused("keep = self.lock")


def test_the_guard_of_the_lock_refuses_every_way_a_handle_can_get_out_of_a_reviewed_method() -> (
    None
):
    """Each fixture is the body of the real `query()` (a reviewed method) with a way out: only that
    method is read (the whole file is the next test), and it must show exactly what is pinned."""
    one = [(c, m, bk, t) for (_f, c, m, bk, t) in _pinned() if m == "query"]
    assert (
        len(one) == 1
    )  # the real one: `return self._shared_conn.execute(...).fetchall()` under the lock

    def in_query(body: str) -> str:
        lines = "".join(f"        {line}\n" for line in body.splitlines())
        return f"class Database:\n    def query(self, sql, params=()):\n{lines}"

    def refused_in_query(text: str) -> bool:
        problems, sites = db_violations(text, CONNECTION)
        return bool(problems) or [(c, m, bk, t) for (_f, c, m, bk, t) in sites] != one

    good = "with self.lock:\n    return self._shared_conn.execute(sql, params).fetchall()"
    assert not refused_in_query(in_query(good))
    inside = {  # each INSIDE `query()`, a reviewed method
        "a cursor read after the lock": "with self.lock:\n    cursor = self._shared_conn.execute(sql, params)\nreturn cursor.fetchall()",
        "a direct alias used after the lock": "with self.lock:\n    c = self._shared_conn\nreturn c.execute(sql, params).fetchall()",
        "a chained alias": "with self.lock:\n    c = self._shared_conn\n    alias = c\nreturn alias.execute(sql, params).fetchall()",
        "a closure": "with self.lock:\n    c = self._shared_conn\n    def later():\n        return c.execute(sql, params).fetchall()\nreturn later()",
        "a keyword argument": "with self.lock:\n    return Tx(conn=self._shared_conn)",
        "a lambda": "return lambda: self._shared_conn.execute(sql, params).fetchall()",
        "a bound method": "with self.lock:\n    return self._shared_conn.execute",
        "another object's connection under this lock": "with self.lock:\n    return other._shared_conn.execute(sql, params).fetchall()",
        "getattr with the string": "with self.lock:\n    return getattr(self, '_shared_conn').execute(sql, params).fetchall()",
        "vars with the string": "with self.lock:\n    return vars(self)['_shared_conn'].execute(sql, params).fetchall()",
        "a bare name": "return _shared_conn.execute(sql, params).fetchall()",
        "no lock": "return self._shared_conn.execute(sql, params).fetchall()",
        "a closure defined in the lock": "with self.lock:\n    def later():\n        return self._shared_conn.execute(sql, params).fetchall()\nreturn later()",
        "a cursor made in exclusive() and read after it": "with self.exclusive('tuple query') as conn:\n    cursor = conn.cursor()\n    cursor.execute(sql, params)\nreturn cursor.fetchall()",
        "a cursor made in write() and read after it": "with self.write() as conn:\n    cursor = conn.execute(sql, params)\nreturn cursor.fetchall()",
        "a manager stored first": "access = self.exclusive('tuple query')\nwith access as conn:\n    cursor = conn.cursor()\n    cursor.execute(sql, params)\nreturn cursor.fetchall()",
        "a door's as bound to an attribute": "with self.exclusive('tuple query') as self._batch_conn:\n    cursor = self._batch_conn.cursor()\n    cursor.execute(sql, params)\nreturn cursor.fetchall()",
        "a door's as bound to a subscript": "with self.exclusive('tuple query') as self.__dict__['c']:\n    pass\nreturn []",
        "a door call passed as an argument": "return _query_tuples(self.exclusive('tuple query'), sql, params)",
        "a door in a return": "return self.exclusive('tuple query')",
        "a door in a lambda": "return lambda: self.write()",
        "a door in a comprehension": "return [self.reading() for _ in range(2)]",
        "a lock in an assignment": "held = self.lock\nwith held:\n    return self._shared_conn.execute(sql, params).fetchall()",
        "another lock": "with other.lock:\n    return self._shared_conn.execute(sql, params).fetchall()",
    }  # fmt: skip
    for what, body in inside.items():
        assert refused_in_query(in_query(body)), what


def test_the_guard_of_the_lock_refuses_a_moved_or_changed_pinned_statement_and_a_new_home() -> None:
    real = (API / "src" / "crewhub_loops" / CONNECTION).read_text(encoding="utf-8")

    def mutated(old: str, new: str) -> str:
        assert real.count(old) == 1, old
        return real.replace(old, new)

    # the cleanup of `authorizing()` moved outside the lock
    cleanup = "                _AUTHORIZED.discard(id(conn))\n"
    assert _refused(
        mutated(cleanup, "                pass\n        _AUTHORIZED.discard(id(conn))\n")
    )
    # `authorizing()` split into two locked blocks with the `yield` unlocked between them
    one_block = (
        "        with self.lock:\n"
        "            if id(conn) in _AUTHORIZED:\n"
        '                raise AuthorizerBusyError("a statement cannot be run inside a statement")\n'
        "            _AUTHORIZED.add(id(conn))\n"
        "            try:\n"
        "                conn.set_authorizer(judge)\n"
        "                yield\n"
        "            finally:\n"
        "                with suppress(sqlite3.Error):  # (a closed connection has nothing to clear)\n"
        "                    conn.set_authorizer(None)\n"
        "                _AUTHORIZED.discard(id(conn))\n"
    )
    two_blocks = (
        "        with self.lock:\n"
        "            if id(conn) in _AUTHORIZED:\n"
        '                raise AuthorizerBusyError("a statement cannot be run inside a statement")\n'
        "            _AUTHORIZED.add(id(conn))\n"
        "            conn.set_authorizer(judge)\n"
        "        try:\n"
        "            yield\n"
        "        finally:\n"
        "            with self.lock:\n"
        "                with suppress(sqlite3.Error):\n"
        "                    conn.set_authorizer(None)\n"
        "                _AUTHORIZED.discard(id(conn))\n"
    )
    assert _refused(mutated(one_block, two_blocks))
    # the COMMIT moved before the commit guard
    guard = (
        "                    guard = commit_guard.get()\n"
        "                    if guard is not None:\n"
        "                        guard(self._shared_conn)  # raises: the whole transaction rolls back below\n"
    )
    commit = real[
        real.index(
            '                    try:\n                        self._shared_conn.execute("COMMIT")\n'
        ) :
    ]
    commit = (
        commit[: commit.index("                        raise\n")]
        + "                        raise\n"
    )
    assert _refused(mutated(guard + commit, commit + guard))
    # a pinned unlocked statement changed, a new method, a nested folder, another class, a module function
    assert _refused(
        mutated("return conn is self._shared_conn", "return self._shared_conn.execute('x')")
    )
    assert _refused(
        real
        + "\n    def peek(self):\n        with self.lock:\n            return self._shared_conn.cursor()\n"
    )


def test_the_guard_of_the_lock_refuses_a_new_method_that_touches_a_door() -> None:
    real = (API / "src" / "crewhub_loops" / CONNECTION).read_text(encoding="utf-8")
    # a NEW method with the escape through doors only (the manager stored first, or not)
    for door in ("access = self.exclusive('t')", "access = self.write()"):
        assert _refused(
            real
            + f"\n    def query_tuples(self, sql):\n        {door}\n        with access as conn:\n"
            "            cursor = conn.cursor()\n            cursor.execute(sql)\n        return cursor.fetchall()\n"
        ), door
    helper = (  # Astra's: the door call is an ARGUMENT, the helper makes the cursor
        "\n\ndef _query_tuples(access, sql, params):\n    with access as conn:\n"
        "        cursor = conn.cursor()\n        cursor.execute(sql, params)\n    return cursor.fetchall()\n"
    )
    assert _refused(
        real.replace(
            "    def owns(self",
            "    def query_tuples(self, sql, params=()):\n"
            "        return _query_tuples(self.exclusive('x'), sql, params)\n\n    def owns(self",
        )
        + helper
    )


def test_the_guard_of_the_lock_refuses_a_changed_lock_creation_or_owner_test() -> None:
    real = (API / "src" / "crewhub_loops" / CONNECTION).read_text(encoding="utf-8")
    assert _refused(real.replace("threading.RLock()", "threading.Lock()"))
    assert _refused(
        real.replace("_DatabaseLock(threading.RLock(), self._write_block)", "threading.RLock()")
    )
    assert _refused(real.replace("self.lock._is_owned()", "self.lock._is_owned"))


def test_the_guard_of_the_lock_refuses_a_lock_door_in_a_new_home() -> None:
    real = (API / "src" / "crewhub_loops" / CONNECTION).read_text(encoding="utf-8")
    assert _refused(real + "\n    def lockless(self):\n        return self.lock\n")
    assert _refused(real, "db/sub/x.py")
    assert _refused(real.replace("class Database:", "class Other:"))
    assert _refused(real + "\n\ndef f(db):\n    return db._shared_conn\n")


def test_the_guard_of_the_lock_refuses_a_lazy_read_out_of_the_read_window() -> None:
    real = (API / "src" / "crewhub_loops" / READING).read_text(encoding="utf-8")
    assert reading_sites(real) == READ_PINNED
    for what, new in {
        "an iterator out of a window": real
        + "\n    def iter_rows(self, sql):\n        return iter(self.__use().execute(sql))\n",
        "a cursor out of query()": real.replace(
            "return self.__use().execute(sql, params).fetchall()",
            "return self.__use().execute(sql, params)",
        ),
        "a generator": real
        + "\n    def rows(self, sql):\n        yield from self.__use().execute(sql)\n",
        "a cursor kept": real.replace("            cur.close()", "            pass"),
    }.items():
        assert reading_sites(new) != READ_PINNED, what


def test_no_module_outside_the_database_package_names_the_shared_connection() -> None:
    db_dir = str(API / "src" / "crewhub_loops" / "db") + "/"
    found = []
    for root in (API / "src", API / "tests"):
        for p in files_in(root):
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


# ---- the change detector (CL-878, the coordinator's rule): the guards above explain what the door
# must look like; THIS is what stops a change that no rule thought of. Every function, method, class
# attribute, decorator and module-level statement of every file of `db/` is fingerprinted
# (tests/db_fingerprint.py), and a difference from tests/db_fingerprints.json fails until the PR
# updates the pins (and so shows the reviewer, and the coordinator, the change).


def _pins() -> dict[str, str]:
    return json.loads(PINS.read_text(encoding="utf-8"))


def _changed(rel: str, text: str) -> list[str]:
    """What a changed file of `db/` shows against the pins of that file."""
    pinned = {k: v for k, v in _pins().items() if k.startswith(f"{rel}::")}
    return compare(fingerprints({rel: text}), pinned)


def _named(rel: str, text: str) -> list[str]:
    """The same, without the entry of the ordered file (every change moves that one too): the names."""
    return [line for line in _changed(rel, text) if not line.endswith("::<file>")]


def test_db_matches_its_pins_in_every_file_and_name() -> None:
    diff = compare(fingerprints(read_sources()), _pins())
    assert not diff, explain(diff)


def test_the_detector_names_the_path_and_the_name_and_says_how_to_update() -> None:
    message = explain(
        _named(
            CONNECTION,
            (API / "src/crewhub_loops" / CONNECTION).read_text().replace("def owns(", "def owns2("),
        )
    )
    assert "db/connection.py::Database.owns2" in message
    assert "db/connection.py::Database.owns" in message
    assert "uv run python tests/db_fingerprint.py --write" in message
    assert "sensitive-paths" in message


def test_the_detector_refuses_the_rounds_honest_shapes_in_reading_py() -> None:
    real = (API / "src/crewhub_loops" / READING).read_text(encoding="utf-8")
    assert _named(READING, real) == []
    cached = real.replace(
        "        self.__owner = threading.get_ident()\n",
        "        self.__owner = threading.get_ident()\n        self.__cursor = conn.cursor()\n",
    )
    assert _named(READING, cached) == ["CHANGED db/reading.py::ReadTx.__init__"]
    prop = real + "    handle = property(__use)\n"
    assert _named(READING, prop) == ["ADDED   db/reading.py::ReadTx.handle"]
    lazy = (
        real + "\n    def iter_rows(self, sql):\n        return iter(self.__use().execute(sql))\n"
    )
    assert _named(READING, lazy) == ["ADDED   db/reading.py::ReadTx.iter_rows"]


def test_the_detector_refuses_the_rounds_honest_shapes_in_connection_py() -> None:
    real = (API / "src/crewhub_loops" / CONNECTION).read_text(encoding="utf-8")
    assert _named(CONNECTION, real) == []
    tuples = real + (
        "\n    def query_tuples(self, sql):\n        with self.write_tx() as conn:\n"
        "            cursor = conn.cursor()\n            cursor.execute(sql)\n"
        "        return cursor.fetchall()\n"
    )
    assert _named(CONNECTION, tuples) == ["ADDED   db/connection.py::Database.query_tuples"]
    held = real.replace("self.lock._is_owned()", "not self.lock._is_owned()")
    assert _named(CONNECTION, held) == ["CHANGED db/connection.py::Database.lock_held"]
    moved = real.replace("check_opened(self._shared_conn)", "pass")
    assert _named(CONNECTION, moved) == ["CHANGED db/connection.py::Database.__init__"]


def test_the_detector_ignores_only_docstrings_and_comments() -> None:
    real = (API / "src/crewhub_loops" / CONNECTION).read_text(encoding="utf-8")
    quiet = real.replace(
        '"""Whether THIS thread holds', '"""Is it true that THIS thread holds'
    ).replace("    def owns(", "    # a comment\n    def owns(")
    assert quiet != real
    assert _named(CONNECTION, quiet) == []
    # a decorator, a module-level statement, a class attribute and a removed method all show
    assert _named(
        CONNECTION, real.replace("    @contextmanager\n    def exclusive", "    def exclusive")
    ) == ["CHANGED db/connection.py::Database.exclusive"]
    assert _named(CONNECTION, real + "\nBOOM = _AUTHORIZED\n") == ["ADDED   db/connection.py::BOOM"]
    assert _named(
        CONNECTION,
        real.replace(
            "    def owns(self, conn: sqlite3.Connection) -> bool:\n        return conn is self._shared_conn\n",
            "",
        ),
    ) == ["REMOVED db/connection.py::Database.owns"]


def test_a_new_or_removed_file_of_db_fails() -> None:
    now = read_sources()
    assert compare(fingerprints({**now, "db/sneak.py": "x = 1\n"}), _pins()) == [
        "ADDED   db/sneak.py::<file>",
        "ADDED   db/sneak.py::x",
    ]
    fewer = {k: v for k, v in now.items() if k != "db/drain.py"}
    gone = compare(fingerprints(fewer), _pins())
    assert gone and all(line.startswith("REMOVED db/drain.py::") for line in gone)


def test_a_reorder_changes_a_pin_in_a_file_and_in_a_class() -> None:
    drain = (API / "src/crewhub_loops" / "db/drain.py").read_text(encoding="utf-8")
    tail = 'if __name__ == "__main__":\n    sys.exit(main())\n'
    assert drain.count(tail) == 1
    moved = drain.replace(tail, "").replace("def main(", tail + "\n\ndef main(", 1)
    assert _changed("db/drain.py", moved) == ["CHANGED db/drain.py::<file>"]
    # a dataclass-style field swap: every member keeps its own entry, the ordered file entry moves
    before = "class Row:\n    a: int = 1\n    b: str = ''\n"
    after = "class Row:\n    b: str = ''\n    a: int = 1\n"
    pins = fingerprints({"db/x.py": before})
    assert compare(fingerprints({"db/x.py": after}), pins) == ["CHANGED db/x.py::<file>"]


def test_only_function_and_class_docstrings_are_ignored_not_a_module_docstring_or_a_string() -> (
    None
):
    real = (API / "src/crewhub_loops" / "db/drain.py").read_text(encoding="utf-8")
    assert real.startswith('"""')  # drain.py reads it as the CLI help
    assert _changed("db/drain.py", real.replace('"""', '"""Changed. ', 1)) != []
    pins = fingerprints({"db/x.py": "def f():\n    if 1:\n        'a string statement'\n"})
    other = "def f():\n    if 1:\n        'another string statement'\n"
    assert compare(fingerprints({"db/x.py": other}), pins)
