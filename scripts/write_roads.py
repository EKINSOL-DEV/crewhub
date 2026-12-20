"""CL-853 B3a: WRITE_INVENTORY, the roads of the governed writers (the reading half of the check).

A GOVERNED WRITER is a function that writes a governed table (`write_scan` finds it). It is SCOPED when
every one of its governed writes sits in a `with` that opens a write scope, or when every road that
reaches it passes such a `with`; it is PENDING when SOME resolved caller road reaches it without one.
A scope opener is `authorize(...)` or a function that returns one (`return authorize(...)`). A call is
covered when it is in the BODY of a `with` whose item opens a scope; a scope passed in as a callable
parameter counts only when EVERY call of that function passes a lambda that opens one (a missing
argument, a `None`, a name: not covered). A function nobody calls (a route, a callback, a hook) is a
road's start: it is reached from outside. A call whose callee the scanner cannot tie (`x.change_ticket`)
is a road too. Nothing here is a proof; it fails towards PENDING.

`scripts/write-pending-writers.txt` (one `module::function` per line) is the pinned list of the PENDING
writers: the check fails when it differs from what the scanner finds, naming the writer (a new pending
writer, or a writer that is scoped now and still listed). Its line count is the ceiling: it can only
shrink (`check_baseline_growth.py` guards both files). `scripts/write-other-databases.txt`
(`table | database file | module`) names the tables a function writes that are in no catalogue list
because they live in another SQLite file of the program; the check ties each to its module and to the
`CREATE TABLE` there. A TEMP table made in the same module (`CREATE TEMP TABLE name`) is the journal's
own and needs no line. Any other unknown table, and any function whose SQL cannot be read and is not on
the generic list, fails: refuse, never skip. The 312 writers of PENDING tables are not judged here:
they join when their table becomes governed, and a governed table without its writers listed fails.

Honest limits: names and calls, not types; `a.b()` is matched by its bare name when it cannot be tied.
Checks against honest mistakes, not against someone who writes the files themselves.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import write_scan as ws

OPENER = "authorize"
TEMP_TABLE = re.compile(r"CREATE\s+TEMP(?:ORARY)?\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.I)
BOUNDARY = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _bare(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


class Roads:
    def __init__(self, scanner: ws.Scanner) -> None:
        self.sc = scanner
        self.makers = self._makers()

    def _makers(self) -> set[str]:
        """The units that return a scope: `return authorize(...)`."""
        out: set[str] = set()
        for ident, unit in self.sc.funcs.items():
            for root in unit.nodes:
                for node in ws.own(root):
                    if isinstance(node, ast.Return) and isinstance(node.value, ast.Call):
                        if _bare(node.value) == OPENER:
                            out.add(ident)
        return out

    def opens(self, node: ast.AST) -> bool:
        """An expression that opens a scope: a call of `authorize` or of a unit that returns one."""
        if not isinstance(node, ast.Call):
            return False
        if _bare(node) == OPENER:
            return True
        rec = self.sc.rec_of.get(id(node))
        return rec is not None and rec.target in self.makers

    def _param_call(self, node: ast.AST, unit: ws.Fn) -> str | None:
        """`p(...)` where `p` is a parameter of this function: the scope is the caller's."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            for root in unit.nodes:
                if node.func.id in ws.params_of(root):
                    return node.func.id
        return None

    def _item_scoped(self, expr: ast.AST, unit: ws.Fn) -> bool:
        if self.opens(expr):
            return True
        if isinstance(
            expr, ast.IfExp
        ):  # `with scope_for(ids) if scope_for is not None else nullcontext():`
            p = self._param_call(expr.body, unit)
            other = expr.orelse
            plain = isinstance(other, ast.Call) and _bare(other) == "nullcontext"
            return p is not None and plain and self._param_always_scope(unit, p)
        return False

    def _param_always_scope(self, unit: ws.Fn, param: str) -> bool:
        """EVERY call of the unit passes a lambda, for this parameter, that opens a scope."""
        calls = self._sites(unit)
        if not calls:
            return False
        names: list[str] = []
        for root in unit.nodes:
            names = ws.params_of(root)
        shift = 1 if unit.cls and names[:1] in (["self"], ["cls"]) else 0
        index = names.index(param) - shift if param in names else -1
        for rec in calls:
            arg: ast.AST | None = None
            for kw in rec.node.keywords:
                if kw.arg == param:
                    arg = kw.value
            if arg is None and 0 <= index < len(rec.node.args):
                arg = rec.node.args[index]
            if not (isinstance(arg, ast.Lambda) and self.opens(arg.body)):
                return False
        return True

    def covered(self, call: ast.AST, unit: ws.Fn) -> bool:
        """The call is in the body of a `with` that opens a scope (inside its own function only)."""
        prev: ast.AST = call
        cur = self.sc.parent_of.get(id(call))
        while cur is not None and not isinstance(cur, BOUNDARY):
            if isinstance(cur, (ast.With, ast.AsyncWith)) and prev in cur.body:
                if any(self._item_scoped(item.context_expr, unit) for item in cur.items):
                    return True
            prev, cur = cur, self.sc.parent_of.get(id(cur))
        return False

    def _sites(self, unit: ws.Fn) -> list[ws.Rec]:
        """Every call of the unit: the tied ones, and the ones that carry its bare name untied."""
        tied = list(self.sc.by_target.get(unit.ident, []))
        untied = [r for r in self.sc.unknown_by_bare.get(unit.bare, []) if r.unit is not unit]
        return tied + untied

    def own_scoped(self, unit: ws.Fn, governed: frozenset[str]) -> bool:
        mine = [call for call, table in unit.write_calls if table in governed]
        return bool(mine) and all(self.covered(c, unit) for c in mine)

    def open_road(self, unit: ws.Fn) -> bool:
        """Some road reaches the unit without a scope: its caller is not in a scoped `with` all the way
        up, or a function with no caller (called from outside) is reached."""
        seen = {unit.ident}
        todo = [unit]
        while todo:
            cur = todo.pop()
            sites = self._sites(cur)
            if not sites:
                return True
            for rec in sites:
                if self.covered(rec.node, rec.unit):
                    continue
                if rec.unit.ident not in seen:
                    seen.add(rec.unit.ident)
                    todo.append(rec.unit)
        return False

    def writers(self, governed: frozenset[str]) -> dict[str, ws.Fn]:
        return {i: u for i, u in sorted(self.sc.funcs.items()) if u.writes & governed}

    def pending(self, governed: frozenset[str]) -> set[str]:
        return {
            i
            for i, u in self.writers(governed).items()
            if not self.own_scoped(u, governed) and self.open_road(u)
        }


def parse_other(lines: list[str]) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """`table | database file | module` -> {table: (database file, module)}."""
    out: dict[str, tuple[str, str]] = {}
    problems: list[str] = []
    for line in lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts):
            problems.append(
                f"other-database line needs `table | database file | module`: {line[:80]}"
            )
        elif parts[0] in out:
            problems.append(f"other-database list names {parts[0]} twice")
        else:
            out[parts[0]] = (parts[1], parts[2])
    return out, problems


def unknown_tables(
    sc: ws.Scanner, sources: dict[str, str], known: frozenset[str]
) -> dict[str, set[str]]:
    """Tables a function writes that no catalogue list holds, and a TEMP table of its own module is not
    one: {table: the modules that write it}."""
    out: dict[str, set[str]] = {}
    for unit in sc.funcs.values():
        temp = {t.lower() for t in TEMP_TABLE.findall(sources.get(unit.module, ""))}
        for table in unit.writes:
            if table not in known and table not in temp:
                out.setdefault(table, set()).add(unit.module)
    return out


def check(
    sc: ws.Scanner,
    sources: dict[str, str],
    governed: frozenset[str],
    known: frozenset[str],
    pending_lines: list[str],
    other_lines: list[str],
    generic: frozenset[str],
) -> list[str]:
    """The problems of WRITE_INVENTORY (empty: it holds)."""
    found: list[str] = []
    for unit in sc.funcs.values():  # refuse, never skip
        if unit.problems and unit.ident not in generic:
            found.append(f"WRITE_INVENTORY: cannot read {unit.ident}: {unit.problems[0]}")
    roads = Roads(sc)
    now = roads.pending(governed)
    listed = set(pending_lines)
    if len(listed) != len(pending_lines):
        found.append("the pending writers list names a writer twice")
    for w in sorted(now - listed):
        found.append(f"pending writer not on the list (scope its road or ask for the line): {w}")
    for w in sorted(listed - now):
        found.append(f"listed as pending but it is scoped or gone (delete the line): {w}")
    other, problems = parse_other(other_lines)
    found += problems
    seen = unknown_tables(sc, sources, known)
    for table in sorted(set(seen) - set(other)):
        found.append(f"table {table} (written in {sorted(seen[table])}) is in no list")
    for table in sorted(set(other) - set(seen)):
        found.append(
            f"other-database table {table} is not written by any function (delete the line)"
        )
    for table in sorted(set(seen) & set(other)):
        file, module = other[table]
        if seen[table] != {module}:
            found.append(f"table {table}: written in {sorted(seen[table])}, the list says {module}")
        elif not re.search(
            rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{re.escape(table)}\b",
            sources.get(module, ""),
            re.I,
        ):
            found.append(f"table {table}: {module} has no CREATE TABLE for it (database {file})")
    return found


def read_lines(path: Path) -> list[str]:
    raw = path.read_bytes()
    if b"\r" in raw:
        raise ValueError(f"{path.name}: a carriage return")
    return [x for x in raw.decode("utf-8").split("\n") if x.strip() and not x.startswith("#")]


# -- the bites: each plants one miss in a small fixture and the check must name it ---------------

GOVERNED_FX = frozenset({"tickets", "ticket_labels"})
KNOWN_FX = GOVERNED_FX | {"zz_known"}
WRITE = "tx.execute('UPDATE tickets SET status = ? WHERE id = ?', (1, t))"
BASE = (
    "def scope(tx):\n    return authorize(tx, (), ())\n"
    f"def move(tx, t):\n    with scope(tx):\n        {WRITE}\n"
    "def route(tx):\n    move(tx, 1)\n"
)
SHARED = (
    f"def ins(tx, t):\n    {WRITE}\n"
    "def good(tx):\n    with scope(tx):\n        ins(tx, 1)\n"
    "def scope(tx):\n    return authorize(tx, (), ())\n"
)
PARAM = (
    "from contextlib import nullcontext\n"
    "def renum(tx, t, scope_for=None):\n"
    "    with scope_for(t) if scope_for is not None else nullcontext():\n"
    f"        {WRITE}\n"
    "def scope(tx):\n    return authorize(tx, (), ())\n"
)
OTHER = "capped | write-boundary.db | rec.py"
REC = "def put(c):\n    c.execute('INSERT INTO capped VALUES (1)')\nCREATE_ = 'CREATE TABLE IF NOT EXISTS capped (a)'\n"

# label, {module: text}, pending lines, other-database lines, generic functions, what the problems must hold ("": none)
CASES: list[tuple[str, dict[str, str], list[str], list[str], frozenset[str], str]] = [
    ("a scoped writer on no list holds", {"w": BASE}, [], [], frozenset(), ""),
    (
        "a new pending writer",
        {"w": BASE + f"def raw(tx, t):\n    {WRITE}\n"},
        [],
        [],
        frozenset(),
        "not on the list",
    ),
    (
        "a pending line of a scoped writer",
        {"w": BASE},
        ["w.py::move"],
        [],
        frozenset(),
        "scoped or gone",
    ),
    (
        "a pending line of a writer that is gone",
        {"w": BASE},
        ["w.py::gone"],
        [],
        frozenset(),
        "scoped or gone",
    ),
    (
        "a writer named twice",
        {"w": BASE + f"def raw(tx, t):\n    {WRITE}\n"},
        ["w.py::raw"] * 2,
        [],
        frozenset(),
        "twice",
    ),
    ("one road in a scope holds", {"w": SHARED}, [], [], frozenset(), ""),
    (
        "a second road without a scope",
        {"w": SHARED + "def other(tx):\n    ins(tx, 2)\n"},
        [],
        [],
        frozenset(),
        "w.py::ins",
    ),
    (
        "a road through a caller that is itself open",
        {"w": SHARED + "def mid(tx):\n    ins(tx, 3)\ndef top(tx):\n    mid(tx)\n"},
        [],
        [],
        frozenset(),
        "w.py::ins",
    ),
    (
        "a call tied to nothing is a road",
        {"w": SHARED + "def far(tx, svc):\n    svc.ins(tx, 4)\n"},
        [],
        [],
        frozenset(),
        "w.py::ins",
    ),
    (
        "a write beside the scope, not in it",
        {
            "w": "def scope(tx):\n    return authorize(tx, (), ())\n"
            f"def m(tx, t):\n    with scope(tx):\n        pass\n    {WRITE}\n"
        },
        [],
        [],
        frozenset(),
        "w.py::m",
    ),
    (
        "a write in the with-item, not its body",
        {
            "w": "def scope(tx):\n    return authorize(tx, (), ())\n"
            f"def m(tx, t):\n    with tx.execute('UPDATE tickets SET a = 1'), scope(tx):\n        pass\n"
        },
        [],
        [],
        frozenset(),
        "w.py::m",
    ),
    (
        "a write in a nested function of the scope",
        {
            "w": "def scope(tx):\n    return authorize(tx, (), ())\n"
            f"def m(tx, t):\n    with scope(tx):\n        def inner():\n            {WRITE}\n"
        },
        [],
        [],
        frozenset(),
        "inner",
    ),
    (
        "a scope passed as a lambda by every caller",
        {"w": PARAM + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"},
        [],
        [],
        frozenset(),
        "",
    ),
    (
        "a caller that passes no scope",
        {
            "w": PARAM
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\ndef b(tx):\n    renum(tx, 2)\n"
        },
        [],
        [],
        frozenset(),
        "w.py::renum",
    ),
    (
        "a caller that passes a name, not a lambda",
        {"w": PARAM + "def a(tx, s):\n    renum(tx, 1, s)\n"},
        [],
        [],
        frozenset(),
        "w.py::renum",
    ),
    (
        "a table in no list",
        {"w": "def f(tx):\n    tx.execute('UPDATE zz_unknown SET a = 1')\n"},
        [],
        [],
        frozenset(),
        "zz_unknown",
    ),
    (
        "a catalogue table that no list needs",
        {"w": "def f(tx):\n    tx.execute('UPDATE zz_known SET a = 1')\n"},
        [],
        [],
        frozenset(),
        "",
    ),
    (
        "a temp table of its own module",
        {
            "w": "T = 'CREATE TEMP TABLE zz_tmp (a)'\ndef f(c):\n    c.execute('INSERT INTO zz_tmp VALUES (1)')\n"
        },
        [],
        [],
        frozenset(),
        "",
    ),
    (
        "a temp table made in another module",
        {
            "w": "def f(c):\n    c.execute('INSERT INTO zz_tmp VALUES (1)')\n",
            "x": "T = 'CREATE TEMP TABLE zz_tmp (a)'\n",
        },
        [],
        [],
        frozenset(),
        "zz_tmp",
    ),
    ("an other-database table on its line", {"rec": REC}, [], [OTHER], frozenset(), ""),
    (
        "an other-database table without its line",
        {"rec": REC},
        [],
        [],
        frozenset(),
        "capped",
    ),
    (
        "an other-database line nobody writes",
        {"w": BASE},
        [],
        [OTHER],
        frozenset(),
        "not written by any function",
    ),
    (
        "an other-database line for the wrong module",
        {"rec": REC},
        [],
        ["capped | write-boundary.db | other.py"],
        frozenset(),
        "the list says",
    ),
    (
        "an other-database table with no CREATE TABLE",
        {"rec": "def put(c):\n    c.execute('INSERT INTO capped VALUES (1)')\n"},
        [],
        [OTHER],
        frozenset(),
        "no CREATE TABLE",
    ),
    (
        "an other-database line of the wrong shape",
        {"rec": REC},
        [],
        ["capped | write-boundary.db"],
        frozenset(),
        "needs `table",
    ),
    (
        "SQL that cannot be read",
        {"w": "def f(tx, q):\n    tx.execute(q)\n"},
        [],
        [],
        frozenset(),
        "cannot read w.py::f",
    ),
    (
        "SQL that cannot be read, on the generic list",
        {"w": "def f(tx, q):\n    tx.execute(q)\n"},
        [],
        [],
        frozenset({"w.py::f"}),
        "",
    ),
]


def fixture_scan(modules: dict[str, str]) -> tuple[ws.Scanner, dict[str, str]]:
    sc = ws.Scanner()
    sources = {f"{name}.py": text for name, text in modules.items()}
    for module, text in sources.items():
        sc.add_module(module, text)
    sc.analyse()
    return sc, sources


def run_case(
    case: tuple[str, dict[str, str], list[str], list[str], frozenset[str], str],
) -> list[str]:
    """The problems of one case; [] when it did what it says (a needle must be named, none: clean)."""
    label, modules, pending, other, generic, needle = case
    sc, sources = fixture_scan(modules)
    problems = check(sc, sources, GOVERNED_FX, KNOWN_FX, pending, other, generic)
    if needle:
        return [] if any(needle in p for p in problems) else [f"{label}: not seen ({problems})"]
    return [f"{label}: {p}" for p in problems]


def bites() -> list[str]:
    return [p for case in CASES for p in run_case(case)]
