"""CL-853 S4: the source scanner behind `check_write_inventory.py` (text and AST; nothing runs).

It reads every `*.py` of the API package and, per function (methods and nested functions count
for their outer function): the tables its SQL writes, the SQL it could not resolve, the calls it
makes, and whether it holds a transaction.

SQL is found at its EXECUTION: the first argument of `.execute`, `.executemany` and
`.executescript`, resolved through string constants, f-strings (a placeholder is `{}`), `+`
concatenation, local names assigned in the function and module-level names. Quoted, backticked and
schema-qualified table names are read as the table. A write statement whose table is a `{}` is
DYNAMIC; an argument that cannot be resolved at all is UNRESOLVED. Both are reported, never skipped.
A second net reads every upper-case `INSERT INTO`, `UPDATE`, `DELETE FROM` and `REPLACE INTO` inside
a string of the function (SQL kept in a list, passed on, or built elsewhere).

Calls are resolved by the file's imports (`from x import f`, `import x as y`, relative imports), by
`self` (same class) and by `tx` (the `Tx` class). `reach` follows only these STRICT edges. A call on
any other receiver is AMBIGUOUS: `candidates` names every function of that bare name, and the
writers check follows such an edge to the candidates that write a governed table (over-approximating
on purpose: a writer reached only that way is listed, never missed).
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

EXEC_NAMES = frozenset({"execute", "executemany", "executescript"})
HOLDERS = frozenset({"write_tx", "write", "exclusive"})
TABLE = r"""(?:["`\[]?\w+["`\]]?\.)?["`\[]?(\{\}|\w+)["`\]]?"""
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


@dataclass
class Func:
    module: str
    name: str
    params: tuple[str, ...] = ()
    writes: set[str] = field(default_factory=set)
    dynamic: int = 0  # write statements whose table is a placeholder
    unresolved: int = 0  # execute calls whose SQL could not be resolved
    unknown: set[str] = field(default_factory=set)  # written names that are no table of the schema
    calls: set[tuple[str, str | None, str]] = field(default_factory=set)  # (kind, base, name)
    holds: bool = False  # opens a transaction itself

    @property
    def ident(self) -> str:
        return f"{self.module}:{self.name}"

    @property
    def cls(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""

    @property
    def bare(self) -> str:
        return self.name.rsplit(".", 1)[-1]


def _module_path(dotted: str, here: str) -> str:
    """`crewhub_loops.domain.x` -> `domain/x.py`; a relative import is read against `here`."""
    if dotted.startswith("."):
        level = len(dotted) - len(dotted.lstrip("."))
        base = here.split("/")[:-1]
        base = base[: len(base) - (level - 1)] if level > 1 else base
        rest = dotted.lstrip(".")
        parts = base + ([p for p in rest.split(".") if p] if rest else [])
        return "/".join(parts) + ".py"
    parts = dotted.split(".")
    return "/".join(parts[1:]) + ".py" if parts[0] == "crewhub_loops" else ""


class Scanner:
    def __init__(self, tables: set[str]) -> None:
        self.tables = tables
        self.funcs: dict[str, Func] = {}
        self.imports: dict[str, dict[str, tuple[str, str | None]]] = {}
        self.by_bare: dict[str, list[Func]] = defaultdict(list)

    # -- text of a SQL expression --------------------------------------------------------------

    def _text(
        self,
        node: ast.AST,
        local: dict[str, list[ast.AST]],
        consts: dict[str, ast.AST],
        depth: int = 0,
    ) -> list[str] | None:
        """The possible texts of an expression (a name may have several assignments); None when it
        cannot be resolved. A placeholder inside a text is `{}`."""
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
                    inner = None
                    if isinstance(v.value, ast.Name):
                        inner = self._text(v.value, local, consts, depth + 1)
                    out = (
                        [
                            o + (i if inner is not None else "{}")
                            for o in out
                            for i in (inner or [""])
                        ]
                        if inner is not None
                        else [o + "{}" for o in out]
                    )
            return out
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._text(node.left, local, consts, depth + 1)
            right = self._text(node.right, local, consts, depth + 1)
            return [
                (a if left is not None else "{}") + (b if right is not None else "{}")
                for a in (left or [""])
                for b in (right or [""])
            ]
        if isinstance(node, ast.Name):
            sources = local.get(node.id) or ([consts[node.id]] if node.id in consts else [])
            if not sources:
                return None
            texts: list[str] = []
            for s in sources:
                t = self._text(s, local, consts, depth + 1)
                if t is None:
                    return None
                texts.extend(t)
            return texts
        return None

    # -- one file -------------------------------------------------------------------------------

    def add_module(self, module: str, source: str) -> None:
        tree = ast.parse(source)
        imports: dict[str, tuple[str, str | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                dotted = "." * node.level + node.module
                if node.level or node.module.startswith("crewhub_loops"):
                    for a in node.names:
                        imports[a.asname or a.name] = (_module_path(dotted, module), a.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("crewhub_loops"):
                        alias = a.asname or a.name.split(".")[0]
                        imports[alias] = (_module_path(a.name, module), None)
        self.imports[module] = imports
        consts: dict[str, ast.AST] = {}
        for stmt in tree.body:
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            ):
                consts[stmt.targets[0].id] = stmt.value
        stack: list[tuple[ast.AST, str]] = [(tree, "")]
        while stack:
            node, prefix = stack.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    stack.append((child, f"{prefix}{child.name}."))
                elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    self._function(module, prefix, child, consts)
                else:
                    stack.append((child, prefix))

    def _function(
        self,
        module: str,
        prefix: str,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        consts: dict[str, ast.AST],
    ) -> None:
        args = node.args
        params = tuple(a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs])
        fn = Func(module, f"{prefix}{node.name}", params)
        doc = node.body[0] if node.body else None
        local: dict[str, list[ast.AST]] = defaultdict(list)
        for inner in ast.walk(node):
            if isinstance(inner, ast.Assign):
                for t in inner.targets:
                    if isinstance(t, ast.Name):
                        local[t.id].append(inner.value)
            elif isinstance(inner, ast.AugAssign) and isinstance(inner.target, ast.Name):
                local[inner.target.id].append(inner.value)  # `sql += "..."`: another text
        resolved: list[str] = []
        for inner in ast.walk(node):
            if inner is doc:
                continue
            if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                resolved.append(inner.value)  # the second net reads every string
            if isinstance(inner, ast.Call):
                f = inner.func
                if isinstance(f, ast.Attribute) and f.attr in EXEC_NAMES and inner.args:
                    texts = self._text(inner.args[0], local, consts)
                    if texts is None:
                        fn.unresolved += 1
                    else:
                        for t in texts:
                            self._reads(fn, WRITE_SQL, t)
                if isinstance(f, ast.Name):
                    fn.calls.add(("name", None, f.id))
                    fn.holds = fn.holds or f.id in HOLDERS
                elif isinstance(f, ast.Attribute):
                    base = f.value.id if isinstance(f.value, ast.Name) else None
                    fn.calls.add(("attr" if base else "meth", base, f.attr))
                    fn.holds = fn.holds or f.attr in HOLDERS
            elif isinstance(inner, ast.Name) and inner.id in consts:
                t = self._text(inner, local, consts)  # a module-level SQL text the function uses
                for text in t or []:
                    self._reads(fn, UPPER_SQL, text)
        for text in resolved:
            self._reads(fn, UPPER_SQL, text)
        self.funcs[fn.ident] = fn
        self.by_bare[fn.bare].append(fn)

    def _reads(self, fn: Func, pattern: re.Pattern[str], text: str) -> None:
        for m in pattern.finditer(text):
            table = m.group(1).lower()
            if table == "{}":
                fn.dynamic += 1
            elif table in NOT_TABLES:
                continue
            elif table in self.tables:
                fn.writes.add(table)
            else:
                fn.unknown.add(table)

    # -- the call graph -------------------------------------------------------------------------

    def strict(self, fn: Func, call: tuple[str, str | None, str]) -> list[str]:
        kind, base, name = call
        imports = self.imports.get(fn.module, {})
        out: list[str] = []
        if kind == "name":
            out.append(f"{fn.module}:{name}")
            if name in imports:
                path, orig = imports[name]
                out.append(f"{path}:{orig}")
        elif kind == "attr":
            if base in ("self", "cls"):
                out.append(f"{fn.module}:{fn.cls}.{name}" if fn.cls else f"{fn.module}:{name}")
            elif base == "tx":
                out.append(f"domain/tx.py:Tx.{name}")
            elif base in imports:
                path, orig = imports[base]
                if orig is None:  # `import crewhub_loops.x as y`
                    out.append(f"{path}:{name}")
                else:
                    out.append(
                        f"{path.removesuffix('.py')}/{orig}.py:{name}"
                    )  # `from pkg import mod`
                    out.append(f"{path}:{orig}.{name}")  # `from mod import Class`; Class.method
        return [t for t in out if t in self.funcs]

    def loose(self, fn: Func, call: tuple[str, str | None, str]) -> list[str]:
        """Every function of that bare name, for a call on an unknown receiver."""
        kind, _base, name = call
        if kind == "name" or self.strict(fn, call):
            return []
        return [c.ident for c in self.by_bare.get(name, ())]

    def edges(self, fn: Func) -> list[str]:
        """Where `fn` can go: its strict call targets, and, for a call on an unknown receiver, the
        one function of that bare name when there is exactly one and the name has an underscore
        (`.add` or `.get` could be anything: no guess)."""
        out: list[str] = []
        for call in sorted(fn.calls, key=str):
            found = self.strict(fn, call)
            if not found and call[0] != "name":
                same = self.by_bare.get(call[2], [])
                found = [same[0].ident] if len(same) == 1 and "_" in call[2] else []
            out.extend(found)
        return out

    barriers: frozenset[str] = frozenset()  # functions whose own calls are not followed

    def reach(
        self, start: str, closed: dict[str, tuple[str, ...]] | None = None
    ) -> tuple[set[str], set[str]]:
        """(every table written by `start` or anything it reaches, every function reached). A
        function with a declared closed set writes those tables (its SQL names the table at run
        time)."""
        closed = closed or {}
        seen: set[str] = set()
        tables: set[str] = set()
        todo = [start]
        while todo:
            ident = todo.pop()
            if ident in seen or ident not in self.funcs:
                continue
            seen.add(ident)
            fn = self.funcs[ident]
            tables |= fn.writes | set(closed.get(ident, ()))
            if ident not in self.barriers:
                todo.extend(self.edges(fn))
        return tables, seen

    def callers(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for ident, fn in self.funcs.items():
            for target in [] if ident in self.barriers else self.edges(fn):
                out[target].add(ident)
        return out


def package_sources(src: Path) -> dict[str, str]:
    return {
        str(p.relative_to(src)): p.read_text(encoding="utf-8") for p in sorted(src.rglob("*.py"))
    }
