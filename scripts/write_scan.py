"""CL-853 B2b: the source scanner behind `check_write_sites.py` (text and AST; nothing runs).

It reads every `*.py` of the API package and, per function (methods count under their class; a nested
function or a lambda counts for the function that holds it, as the write journal names it): the tables its
SQL writes, the statements whose table it cannot name, and the statements it only forwards.

A statement is found at its EXECUTION: the first argument of `.execute`, `.executemany`,
`.executescript` and, for what they write, `.query`, `.query_one`, `.query_tuples`. Its text is read
through string constants, f-strings, `+`, names assigned in the function (a tuple unpack of constants,
an `a if c else b` of constants), module-level constants and a subscript of a module-level dict of
constants (`_SET_FLAG[flag]`), and a PARAMETER of the function when every call of the function in the
package gives it a literal (`_write(conn, "agent_lanes", ...)`). A second net reads every upper-case
`INSERT INTO`, `UPDATE`, `DELETE FROM` and `REPLACE INTO` in any string of the function.

What it cannot read it says, never skips:
- DYNAMIC: a write statement whose table is still `{}` after all of the above;
- UNRESOLVED: an `execute` whose text is none of the above and not a parameter (a text read from a
  file, a call result);
- FORWARDS: an `execute` whose text is a parameter of the function (or of a lambda inside it): the text
  is another function's, found there by the second net; such a function is not a site by itself.
A call on a receiver that is not a database handle (`service.execute(db, ...)`) is read only when its
text resolves.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

EXEC_NAMES = frozenset({"execute", "executemany", "executescript"})
QUERY_NAMES = frozenset({"query", "query_one", "query_tuples"})
# receivers (the last name of the expression) that are database handles; a call on any other name
# is read only when its text resolves, so `service.execute(db, ...)` is not an unreadable statement
SQL_RECEIVERS = frozenset(
    {
        "tx",
        "_tx",
        "reader",
        "_reader",
        "conn",
        "_conn",
        "_shared_conn",
        "scratch_conn",
        "dst",
        "db",
        "_db",
        "writer",
        "cur",
        "cursor",
        "raw",
        "self",
    }
)
HOLDERS = frozenset({"write_tx", "write", "exclusive"})
TABLE = r"""(?:["`\[]?(\w+)["`\]]?\.)?["`\[]?(\{\}|\w+)["`\]]?"""
WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+"
    + TABLE,
    re.I,
)
UPPER_SQL = re.compile(
    r"\b(?:INSERT (?:OR \w+ )?INTO|REPLACE INTO|UPDATE|DELETE FROM) "
    + TABLE
    + r"(?=\s*(?:\(|SET\b|VALUES\b|SELECT\b|WHERE\b|DEFAULT\b|RETURNING\b|;|$))"
)
# words an `UPDATE ` / `DELETE FROM ` can be followed by that are not a table
NOT_TABLES = frozenset({"set", "or", "where", "select", "values", "only", "from", "the", "of"})
MAX_TEXTS = 64


@dataclass
class Fn:
    module: str
    name: str  # `Class.method` or `function`; nested functions and lambdas count for this one
    params: tuple[str, ...] = ()  # without `self` / `cls`
    writes: set[str] = field(default_factory=set)  # table names (a `temp.` table is not one)
    dynamic: int = 0  # write statements whose table is still `{}`
    unresolved: int = 0  # executes whose text cannot be read
    forwards: int = 0  # executes whose text is a parameter
    builds_tx: bool = False  # calls `Tx(...)`: a transaction made from a bare connection
    holds: bool = False  # opens a transaction or a connection write itself
    calls: set[str] = field(default_factory=set)  # bare names of everything it calls
    node: ast.AST | None = None

    @property
    def ident(self) -> str:
        return f"{self.module}::{self.name}"

    @property
    def bare(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def takes_tx(self) -> bool:
        return "tx" in self.params


@dataclass
class Call:
    positional: tuple[ast.expr, ...]
    keywords: dict[str, ast.expr]
    starred: bool


def _strings(node: ast.AST) -> list[str]:
    return [
        c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)
    ]


class Scanner:
    def __init__(self) -> None:
        self.funcs: dict[str, Fn] = {}
        self.consts: dict[str, dict[str, ast.AST]] = {}
        self.calls: dict[str, list[tuple[str, Call]]] = defaultdict(
            list
        )  # bare name -> (module, call)
        self._bare: dict[str, list[Fn]] = defaultdict(list)

    # -- reading the package -----------------------------------------------------------------

    def add_module(self, module: str, source: str) -> None:
        tree = ast.parse(source)
        consts: dict[str, ast.AST] = {}
        for stmt in tree.body:
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            ):
                consts[stmt.targets[0].id] = stmt.value
        self.consts[module] = consts
        stack: list[tuple[ast.AST, str]] = [(tree, "")]
        while stack:
            node, prefix = stack.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    stack.append((child, f"{prefix}{child.name}."))
                elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    self._function(module, prefix, child)
                else:
                    stack.append((child, prefix))
        for node in ast.walk(tree):  # every call in the file, for the literals a parameter gets
            if isinstance(node, ast.Call):
                f = node.func
                bare = (
                    f.id
                    if isinstance(f, ast.Name)
                    else f.attr
                    if isinstance(f, ast.Attribute)
                    else ""
                )
                if bare:
                    self.calls[bare].append(
                        (
                            module,
                            Call(
                                tuple(node.args),
                                {k.arg: k.value for k in node.keywords if k.arg},
                                any(isinstance(a, ast.Starred) for a in node.args)
                                or any(k.arg is None for k in node.keywords),
                            ),
                        )
                    )

    def _function(
        self, module: str, prefix: str, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        a = node.args
        names = [x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]]
        if prefix and names and names[0] in ("self", "cls"):
            names = names[1:]
        fn = Fn(module, f"{prefix}{node.name}", tuple(names), node=node)
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                f = inner.func
                if isinstance(f, ast.Name):
                    fn.calls.add(f.id)
                    fn.holds = fn.holds or f.id in HOLDERS
                    fn.builds_tx = fn.builds_tx or f.id == "Tx"
                elif isinstance(f, ast.Attribute):
                    fn.calls.add(f.attr)
                    fn.holds = fn.holds or f.attr in HOLDERS
        self.funcs[fn.ident] = fn
        self._bare[fn.bare].append(fn)

    # -- the text of an expression -----------------------------------------------------------

    def _values(self, fn: Fn, name: str, depth: int) -> list[str] | None:
        """What a parameter can be: the literal strings every call of `fn` gives it."""
        if name not in fn.params or depth > 3:
            return None
        index = fn.params.index(name)
        method = "." in fn.name
        found: list[str] = []
        sites = self.calls.get(fn.bare, [])
        if fn.bare.startswith("_"):  # a private name is called from its own module only
            sites = [s for s in sites if s[0] == fn.module]
        if not sites:
            return None
        for _module, call in sites:
            if call.starred:
                return None
            arg = call.keywords.get(name)
            if arg is None:
                # a call `obj.meth(a)` has no self among its arguments; `f(a)` and `mod.f(a)` the same
                position = index
                if method and position >= len(call.positional):
                    return None
                if position >= len(call.positional):
                    return None
                arg = call.positional[position]
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                return None
            found.append(arg.value)
        return sorted(set(found))

    def _text(
        self,
        fn: Fn,
        node: ast.AST,
        local: dict[str, list[ast.AST]],
        consts: dict[str, ast.AST],
        depth: int = 0,
    ) -> list[str] | None:
        """The possible texts of an expression, None when it cannot be read. A placeholder that
        cannot be read inside a text is `{}`."""
        if depth > 6:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.JoinedStr):
            out = [""]
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    out = [o + v.value for o in out]
                elif isinstance(v, ast.FormattedValue):
                    inner = self._text(fn, v.value, local, consts, depth + 1)
                    out = [o + i for o in out for i in (inner if inner is not None else ["{}"])]
                if len(out) > MAX_TEXTS:
                    return None
            return out
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._text(fn, node.left, local, consts, depth + 1)
            right = self._text(fn, node.right, local, consts, depth + 1)
            out = [
                (a if left is not None else "{}") + (b if right is not None else "{}")
                for a in (left or [""])
                for b in (right or [""])
            ]
            return out if len(out) <= MAX_TEXTS else None
        if isinstance(node, ast.IfExp):
            a = self._text(fn, node.body, local, consts, depth + 1)
            b = self._text(fn, node.orelse, local, consts, depth + 1)
            return None if a is None or b is None else a + b
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            table = consts.get(node.value.id)
            if isinstance(table, ast.Dict):  # `_SET_FLAG[flag]`: any of its values
                texts: list[str] = []
                for value in table.values:
                    t = self._text(fn, value, local, consts, depth + 1)
                    if t is None:
                        return None
                    texts.extend(t)
                return texts
            return None
        if isinstance(node, ast.Name):
            sources = local.get(node.id)
            if sources is None and node.id in consts:
                sources = [consts[node.id]]
            if not sources:
                return self._values(fn, node.id, depth)  # a parameter every caller gives a literal
            texts = []
            for s in sources:
                t = self._text(fn, s, local, consts, depth + 1)
                if t is None:
                    return None
                texts.extend(t)
            return texts
        return None

    @staticmethod
    def _local_names(node: ast.AST) -> dict[str, list[ast.AST]]:
        local: dict[str, list[ast.AST]] = defaultdict(list)
        for inner in ast.walk(node):
            if isinstance(inner, ast.Assign):
                for t in inner.targets:
                    if isinstance(t, ast.Name):
                        local[t.id].append(inner.value)
                    elif isinstance(t, ast.Tuple):  # `a, b = (x, y) if c else (z, w)`
                        branches = (
                            [inner.value.body, inner.value.orelse]
                            if isinstance(inner.value, ast.IfExp)
                            else [inner.value]
                        )
                        for i, el in enumerate(t.elts):
                            if isinstance(el, ast.Name):
                                for br in branches:
                                    if isinstance(br, ast.Tuple) and len(br.elts) == len(t.elts):
                                        local[el.id].append(br.elts[i])
                                    else:
                                        local[el.id].append(
                                            ast.Call(func=ast.Name("?"), args=[], keywords=[])
                                        )
            elif isinstance(inner, ast.AugAssign) and isinstance(inner.target, ast.Name):
                local[inner.target.id].append(inner.value)  # `sql += "..."`: another text
            elif isinstance(inner, ast.For) and isinstance(inner.target, ast.Name):
                local[inner.target.id].append(ast.Call(func=ast.Name("?"), args=[], keywords=[]))
        return local

    # -- one function ---------------------------------------------------------------------------

    def analyse(self) -> None:
        for fn in self.funcs.values():
            self._analyse(fn)

    def _analyse(self, fn: Fn) -> None:
        node = fn.node
        assert node is not None
        consts = self.consts[fn.module]
        local = self._local_names(node)
        every_param = set(fn.params)  # a lambda's parameters are forwarders too
        for inner in ast.walk(node):
            if isinstance(inner, ast.Lambda):
                a = inner.args
                every_param |= {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]}
        doc = (
            node.body[0]
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.body
            else None
        )
        for inner in ast.walk(node):
            if inner is doc:
                continue
            if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.args:
                name = inner.func.attr
                if name in EXEC_NAMES or name in QUERY_NAMES:
                    self._statement(fn, inner, name in EXEC_NAMES, local, consts, every_param)
        for text in _strings(node):
            self._reads(fn, UPPER_SQL, text)

    def _statement(
        self,
        fn: Fn,
        call: ast.Call,
        executes: bool,
        local: dict[str, list[ast.AST]],
        consts: dict[str, ast.AST],
        every_param: set[str],
    ) -> None:
        arg = call.args[0]
        texts = self._text(fn, arg, local, consts)
        if texts is not None:
            for t in texts:
                self._reads(fn, WRITE_SQL, t)
            return
        if not executes:
            return  # a `.query*` whose text cannot be read is not judged (the second net still reads strings)
        recv = call.func.value  # type: ignore[attr-defined]
        tail = (
            recv.id
            if isinstance(recv, ast.Name)
            else recv.attr
            if isinstance(recv, ast.Attribute)
            else None
        )
        if tail is not None and tail not in SQL_RECEIVERS:
            return  # `service.execute(db, ...)`: not a database handle
        if isinstance(arg, ast.Name) and arg.id in every_param and arg.id not in local:
            fn.forwards += 1
        else:
            fn.unresolved += 1

    def _reads(self, fn: Fn, pattern: re.Pattern[str], text: str) -> None:
        for m in pattern.finditer(text):
            schema, table = m.group(1), m.group(2).lower()
            if table == "{}":
                fn.dynamic += 1
            elif table in NOT_TABLES or (schema or "").lower() == "temp":
                continue
            else:
                fn.writes.add(table)


def package_sources(src: Path) -> dict[str, str]:
    return {
        str(p.relative_to(src)): p.read_text(encoding="utf-8") for p in sorted(src.rglob("*.py"))
    }


def scan(src: Path) -> Scanner:
    scanner = Scanner()
    for module, text in package_sources(src).items():
        scanner.add_module(module, text)
    scanner.analyse()
    return scanner


def issuer_of(qualname_id: str) -> str:
    """The function an issuer of the write journal is counted under: a nested function or a lambda
    (`outer.<locals>.inner`) belongs to the function that holds it."""
    module, _, qual = qualname_id.partition("::")
    return f"{module}::{qual.split('.<locals>')[0]}"


__all__ = ["Fn", "Scanner", "issuer_of", "scan"]
