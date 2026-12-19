"""CL-853 S4: three generated completeness checks of the write road, each named and run on its own.

    cd services/api && uv run python ../../scripts/check_write_inventory.py [--list-writers]

* GOVERNED_TABLES: every table of the migrated schema has exactly one disposition (governed,
exempt with
  a reason, or pending with its slice), and the declared object, key and value columns exist in
  `PRAGMA table_info`.
* WRITE_INVENTORY: every function that writes a governed table with its own SQL is listed with a
  disposition; a statement whose table name is built at run time (`INTO {}`) must be declared
  with the
  closed set it can name, else the check fails.
* SYSTEM_ACTIONS: the automation action types are exactly `automations.ACTION_TYPES`; every
handler's
  transitive writes (through the call graph below) are covered by the catalogue actions it is
  mapped to.

Each check comes with its BITE: the same check run on a planted miss must fail, or the script fails.
It reads source text and the migrated schema only: no server, no network, no database on disk.
The call graph follows a call by the file's own imports (a name in the same file, an imported
name, an
imported module's function, `self.method` in the same class). It does NOT see a method called on
another object, a callback passed as a value or a name from outside the package: its stated limit,
which a reviewer reads with the mapping.
"""

from __future__ import annotations

import ast
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

from crewhub_loops.auth import write_catalogue as cat  # noqa: E402
from crewhub_loops.auth.permission_catalogue import ACTIONS  # noqa: E402
from crewhub_loops.db.migrate import migrate  # noqa: E402
from crewhub_loops.domain import automations  # noqa: E402

WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+"
    r"(\{\}|[A-Za-z_][A-Za-z_0-9]*)",
    re.I,
)


def _sql_text(node: ast.AST) -> str | None:
    """The text of a string constant or f-string, with every `{...}` as `{}`; None for other
    nodes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}"
            for v in node.values
        )
    return None


class Func:
    def __init__(self, module: str, name: str) -> None:
        self.module, self.name = module, name
        self.writes: set[str] = set()  # tables written with its own SQL
        self.dynamic = False  # a statement whose table is built at run time
        self.calls: set[tuple[str, str | None, str]] = set()  # (kind, base, name)

    @property
    def ident(self) -> str:
        return f"{self.module}:{self.name}"


IMPORTS: dict[str, dict[str, tuple[str, str | None]]] = {}  # module -> alias -> (module path, name)


def _path(dotted: str) -> str:
    parts = dotted.split(".")
    return "/".join(parts[1:]) + ".py" if parts[0] == "crewhub_loops" else ""


def _imports(tree: ast.AST) -> dict[str, tuple[str, str | None]]:
    """Every `from crewhub_loops... import x` of a file, local ones included: alias -> (the
    module's path, the imported name or None for a module). A name that is a module resolves to
    the file `<package>/<name>.py` later, when that file exists."""
    out: dict[str, tuple[str, str | None]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("crewhub_loops")
        ):
            for a in node.names:
                out[a.asname or a.name] = (node.module, a.name)
    return out


def scan(sources: dict[str, str], tables: set[str] | None = None) -> dict[str, Func]:
    """`{module path: source}` -> every function (nested ones are part of their outer function)."""
    funcs: dict[str, Func] = {}
    for module, text in sources.items():
        tree = ast.parse(text)
        IMPORTS[module] = _imports(tree)
        stack: list[tuple[ast.AST, str]] = [(tree, "")]
        while stack:
            node, prefix = stack.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    stack.append((child, f"{prefix}{child.name}."))
                elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    fn = Func(module, f"{prefix}{child.name}")
                    doc = child.body[0] if child.body else None
                    for inner in ast.walk(child):
                        if inner is doc:  # a docstring is prose, never a statement
                            continue
                        text_of = _sql_text(inner)
                        if text_of is not None:
                            for m in WRITE_SQL.finditer(text_of):
                                table = m.group(1).lower()
                                if table == "{}":
                                    fn.dynamic = True
                                elif tables is None or table in tables:
                                    fn.writes.add(table)
                        if isinstance(inner, ast.Call):
                            f = inner.func
                            if isinstance(f, ast.Name):
                                fn.calls.add(("name", None, f.id))
                            elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                                fn.calls.add(("attr", f.value.id, f.attr))
                    funcs[fn.ident] = fn
                else:
                    stack.append((child, prefix))
    return funcs


def package_sources() -> dict[str, str]:
    return {
        str(p.relative_to(SRC)): p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py"))
    }


def _targets(funcs: dict[str, Func], fn: Func, call: tuple[str, str | None, str]) -> list[str]:
    kind, base, name = call
    imports = IMPORTS.get(fn.module, {})
    out: list[str] = []
    if kind == "name":
        out.append(f"{fn.module}:{name}")
        if name in imports:
            mod, orig = imports[name]
            out.append(f"{_path(mod)}:{orig}")
    elif base in ("self", "cls"):
        cls = fn.name.rsplit(".", 1)[0] if "." in fn.name else ""
        out.append(f"{fn.module}:{cls}.{name}" if cls else f"{fn.module}:{name}")
    elif base in imports:
        mod, orig = imports[base]
        out.append(f"{_path(mod + '.' + str(orig))}:{name}")  # `from pkg import module`
        out.append(f"{_path(mod)}:{orig}.{name}")  # `from module import Class`
    return [t for t in out if t in funcs]


def reach(funcs: dict[str, Func], start: str) -> tuple[set[str], bool]:
    """Every table written by `start` or anything it calls, followed through the files' own imports
    (a call by name in the same file, by an imported name, or through an imported module), and
    whether any of them builds a table name at run time. A call it cannot resolve (a method of an
    object, a name from outside the package) is not followed: that is the check's stated limit."""
    seen: set[str] = set()
    todo = [start]
    tables: set[str] = set()
    dynamic = False
    while todo:
        ident = todo.pop()
        if ident in seen or ident not in funcs:
            continue
        seen.add(ident)
        fn = funcs[ident]
        tables |= fn.writes
        dynamic = dynamic or fn.dynamic
        for call in fn.calls:
            todo.extend(_targets(funcs, fn, call))
    return tables, dynamic


# -- the three checks: each returns its list of problems ----------------------------------------


def check_governed_tables(
    conn: sqlite3.Connection,
    governed: dict[str, cat.Governed],
    exempt: dict[str, str],
    pending: frozenset[str],
) -> list[str]:
    problems: list[str] = []
    schema = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    declared = [*governed, *exempt, *pending]
    for table in sorted(schema - set(declared)):
        problems.append(f"table {table} has no disposition")
    for table in sorted(set(declared) - schema):
        problems.append(f"{table} is declared but is not a table of the schema")
    for table in sorted({t for t in declared if declared.count(t) > 1}):
        problems.append(f"table {table} has more than one disposition")
    for table, g in governed.items():
        if table not in schema:
            continue
        columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}  # noqa: S608
        grouped = [c for _, cols in g.groups for c in cols]
        if g.groups and (sorted(grouped) != sorted(columns) or len(grouped) != len(set(grouped))):
            problems.append(f"{table}: the column groups are not a partition of its columns")
        for label, col in (("object", g.object_col), ("key", g.key_col), ("value", g.value_col)):
            if col is not None and col not in columns:
                problems.append(f"{table}: the {label} column {col} does not exist")
    return problems


def check_write_inventory(
    funcs: dict[str, Func],
    governed: set[str],
    writers: dict[str, tuple[str, str]],
    closed: dict[str, tuple[str, ...]],
) -> list[str]:
    problems: list[str] = []
    found = {i for i, f in funcs.items() if f.writes & governed}
    for ident in sorted(found - set(writers)):
        problems.append(f"{ident} writes a governed table and is not in WRITERS")
    for ident in sorted(set(writers) - found):
        problems.append(f"{ident} is in WRITERS but writes no governed table")
    for ident, (disposition, why) in writers.items():
        if disposition not in ("authorize", "exempt", "pending") or not why:
            problems.append(f"{ident}: a disposition (authorize, exempt, pending) and a reason")
    for ident, fn in sorted(funcs.items()):
        if fn.dynamic and ident not in closed:
            problems.append(f"{ident} builds a table name at run time and declares no closed set")
    for ident, tables in closed.items():
        if ident not in funcs or not funcs[ident].dynamic:
            problems.append(f"{ident} declares a closed set but builds no table name at run time")
        for table in tables:
            if table in governed and ident not in writers:
                problems.append(f"{ident}: its closed set names the governed table {table}")
    return problems


def check_system_actions(
    funcs: dict[str, Func],
    mapping: dict[str, cat.SystemAction],
    catalogue_ids: set[str],
    action_types: tuple[str, ...],
) -> list[str]:
    problems: list[str] = []
    if set(mapping) != set(action_types):
        problems.append(
            f"the mapped action types {sorted(mapping)} differ from {sorted(action_types)}"
        )
    if "move" in mapping or any("move" in a for m in mapping.values() for a in m.actions):
        problems.append("a move is not an automation action (automations.py)")
    for atype, m in mapping.items():
        for action in m.actions:
            if action not in catalogue_ids:
                problems.append(f"{atype}: {action} is not a catalogue action")
        tables, dynamic = reach(funcs, m.handler)
        if m.handler not in funcs:
            problems.append(f"{atype}: the handler {m.handler} does not exist")
            continue
        if dynamic:
            problems.append(f"{atype}: a handler path builds a table name at run time")
        for table in sorted(tables - cat.BOOKKEEPING):
            if not any(table in cat.ACTION_TABLES.get(a, ()) for a in m.actions):
                problems.append(f"{atype}: writes {table}, which none of its actions covers")
    return problems


# -- the bites: each plants a miss and requires the check to see it -------------------------------


def _bites(conn: sqlite3.Connection, funcs: dict[str, Func]) -> list[str]:
    fails: list[str] = []
    governed, exempt, pending = dict(cat.GOVERNED), dict(cat.EXEMPT), cat.PENDING
    if not check_governed_tables(
        conn, {**governed, "tickets": cat.Governed("nope", None, None)}, exempt, pending
    ):
        fails.append("GOVERNED_TABLES: a column that does not exist was not caught")
    if not check_governed_tables(conn, governed, exempt, pending - {sorted(pending)[0]}):
        fails.append("GOVERNED_TABLES: a table without a disposition was not caught")
    split = {**governed, "tickets": cat.Governed("id", None, "status", (("a", ("id",)),))}
    if not check_governed_tables(conn, split, exempt, pending):
        fails.append("GOVERNED_TABLES: column groups that miss a column were not caught")
    names = set(governed)
    writers = dict(cat.WRITERS)
    if not check_write_inventory(
        funcs, names, {k: v for k, v in writers.items() if k != sorted(writers)[0]}, cat.CLOSED_SETS
    ):
        fails.append("WRITE_INVENTORY: an unlisted writer was not caught")
    planted = scan({"planted.py": "def f(tx, t):\n    tx.execute(f'UPDATE {t} SET a = 1')\n"})
    if not check_write_inventory({**funcs, **planted}, names, writers, cat.CLOSED_SETS):
        fails.append("WRITE_INVENTORY: an unresolvable table name was not caught")
    ids = {a.id for a in ACTIONS}
    atypes = tuple(automations.ACTION_TYPES)
    first = sorted(cat.SYSTEM_ACTIONS)[0]
    thin = {
        **cat.SYSTEM_ACTIONS,
        first: cat.SystemAction(cat.SYSTEM_ACTIONS[first].handler, ("ticket.assign",)),
    }
    if not check_system_actions(funcs, thin, ids, atypes):
        fails.append(
            "SYSTEM_ACTIONS: a handler that writes a table its mapping lacks was not caught"
        )
    if not check_system_actions(
        funcs, {k: v for k, v in cat.SYSTEM_ACTIONS.items() if k != first}, ids, atypes
    ):
        fails.append("SYSTEM_ACTIONS: an unmapped action type was not caught")
    return fails


def main(argv: list[str]) -> int:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    schema = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    funcs = scan(package_sources(), schema)
    if "--why" in argv:
        for atype, m in cat.SYSTEM_ACTIONS.items():
            print(atype, sorted(reach(funcs, m.handler)[0]))
        return 0
    if "--list-writers" in argv:
        for ident in sorted(i for i, f in funcs.items() if f.writes & set(cat.GOVERNED)):
            print(ident)
        return 0
    ids = {a.id for a in ACTIONS}
    runs = {
        "GOVERNED_TABLES": check_governed_tables(
            conn, dict(cat.GOVERNED), dict(cat.EXEMPT), cat.PENDING
        ),
        "WRITE_INVENTORY": check_write_inventory(
            funcs, set(cat.GOVERNED), cat.WRITERS, cat.CLOSED_SETS
        ),
        "SYSTEM_ACTIONS": check_system_actions(
            funcs, cat.SYSTEM_ACTIONS, ids, tuple(automations.ACTION_TYPES)
        ),
        "BITES": _bites(conn, funcs),
    }
    bad = 0
    for name, problems in runs.items():
        print(f"{name}: {'ok' if not problems else str(len(problems)) + ' problem(s)'}")
        for p in problems:
            print(f"  {p}")
        bad += len(problems)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
