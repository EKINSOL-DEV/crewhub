"""CL-853 B3a: WRITE_INVENTORY, the roads of the governed writers (the reading half of the check).

A GOVERNED WRITER is a function that writes a governed table, directly or through a trigger of the
migrated schema (`write_scan` finds the writes). The unit judged is a PAIR: (writer, governed table), so
a writer pinned for one table cannot pass for another. A pair is SCOPED when every governed write of the
function for that table is in the body of a `with` that opens a write scope, or when every road that
reaches the function passes such a `with`; it is PENDING when SOME road reaches it without one.

Nothing is certain by inference. These are a road start (PENDING): a function nobody calls; a decorated
function; a name used without a call (a callback, `partial`, a variable, a dispatch table, `getattr`); a
call by name that the scanner cannot tie to its callee; a cycle with no caller from outside. These are
never covered by a `with`: a generator or `async def` callee, a generator expression, a closure. A
scope opener is `authorize` of `domain/write_journal.py`, or a function that returns one on EVERY path
(the one bare return allowed is `if not tx.write_journal_on: return nullcontext()`); a parameter or local
named like an opener is not one; a scope passed as a callable parameter counts only when the test is
`param is not None`, the parameter is never reassigned or used without a call, and EVERY call passes a
lambda that opens one. A write whose place in its function cannot be told (a forwarded text, a table only
the scanner's second net read) is UNRESOLVABLE and refused. A governed table with no writer found is a
problem. A function whose SQL cannot be read fails unless it is on the generic list
(`write-generic-executors.txt`; `db/migrate.py::_apply` is on it and has no runtime refusal, so it is
judged by nobody here: its line says why).

`scripts/write-pending-writers.txt` (`module::function | table`, one pair per line) is the pinned list of
the PENDING pairs: the check fails when it differs from what the scanner finds, naming the pair (a new
one, a stale one, a duplicate). Its line count is the ceiling: it can only shrink
(`check_baseline_growth.py` guards both files, and the readers here refuse what that check would count
differently: a comment, a BOM, a line with leading or trailing space, a line of Unicode space only).
`scripts/write-other-databases.txt` (`table | database file | module`) names the tables a function writes
that are in no catalogue list because they live in another SQLite file of the program. Each is proven: the
module holds the file name as a string constant, opens its own `sqlite3.connect`, makes the table with a
`CREATE TABLE` in a string constant, and writes it nowhere as `main.<table>`. A TEMP table made in the
same module is the journal's own and needs no line, unless it is also written as `main.<table>`. The 312
writers of PENDING tables are not judged here: they join when their table becomes governed.

Honest limits: names and calls, not types. Checks against honest mistakes, not against someone who
writes the files themselves.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import NamedTuple

import write_scan as ws

OPENER = "authorize"
OPENER_UNIT = "domain/write_journal.py::authorize"
JOURNAL_OFF = "write_journal_on"  # `if not tx.write_journal_on: return nullcontext()`: the one allowed bare return
TEMP_TABLE = re.compile(r"CREATE\s+TEMP(?:ORARY)?\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.I)
BOUNDARY = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.GeneratorExp)


def _bare(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


class Roads:
    """What is certain about a governed write: its own `with`, or every road to it. Whatever is not certain
    is a road start (PENDING) or UNRESOLVABLE (refused): never SCOPED by inference."""

    def __init__(self, scanner: ws.Scanner, closure: dict[str, set[str]] | None = None) -> None:
        self.sc = scanner
        self.closure = closure or {}
        self.makers: set[str] = set()
        self.bad_makers: dict[str, str] = {}
        self.refs: dict[str, list[str]] = {}
        self.deferred: set[str] = set()
        self._scan_units()
        self._scan_references()

    # -- what the scanner does not say -------------------------------------------------------

    def _scan_units(self) -> None:
        for ident, unit in self.sc.funcs.items():
            returns: list[ast.Return] = []
            for root in unit.nodes:
                if isinstance(root, ast.AsyncFunctionDef):
                    self.deferred.add(ident)
                for node in ws.own(root):
                    if isinstance(node, ast.Return):
                        returns.append(node)
                    elif isinstance(node, ast.Yield | ast.YieldFrom):
                        self.deferred.add(ident)
            if any(isinstance(r.value, ast.Call) and self._is_authorize(r.value) for r in returns):
                why = self._maker_problem(unit, returns)
                if why:
                    self.bad_makers[ident] = why
                else:
                    self.makers.add(ident)

    def _is_authorize(self, call: ast.Call) -> bool:
        rec = self.sc.rec_of.get(id(call))
        return _bare(call) == OPENER and rec is not None and rec.target == OPENER_UNIT

    def _maker_problem(self, unit: ws.Fn, returns: list[ast.Return]) -> str:
        """A maker returns a scope on EVERY path; the one bare return allowed is the journal-off one."""
        for r in returns:
            v = r.value
            if isinstance(v, ast.Call) and self._is_authorize(v):
                continue
            parent = self.sc.parent_of.get(id(r))
            off = (
                isinstance(v, ast.Call)
                and _bare(v) == "nullcontext"
                and isinstance(parent, ast.If)
                and isinstance(parent.test, ast.UnaryOp)
                and isinstance(parent.test.op, ast.Not)
                and isinstance(parent.test.operand, ast.Attribute)
                and parent.test.operand.attr == JOURNAL_OFF
                and r in parent.body
            )
            if not off:
                return f"line {r.lineno}: a return that is not a scope"
        last = unit.nodes[0].body[-1] if unit.nodes and hasattr(unit.nodes[0], "body") else None
        if not isinstance(last, ast.Return):
            return "its last statement is not a return of a scope"
        return ""

    def _scan_references(self) -> None:
        """Every use of a name that is not a call of it: a callback, a variable, a dispatch table, a
        `getattr(x, 'name')`; the road it opens cannot be read."""
        for module, tree in self.sc.trees.items():
            for node in ast.walk(tree):
                name = ""
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    name = node.id
                elif isinstance(node, ast.Attribute):
                    name = node.attr
                elif (
                    isinstance(node, ast.Call)
                    and _bare(node) == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                ):
                    self.refs.setdefault(node.args[1].value, []).append(f"{module}:{node.lineno}")
                    continue
                if not name:
                    continue
                parent = self.sc.parent_of.get(id(node))
                if isinstance(parent, ast.Call) and parent.func is node:
                    continue
                if isinstance(parent, ast.Attribute) and isinstance(node, ast.Name):
                    continue  # the base of `x.y`: a use of x, not a reference to a function named x
                self.refs.setdefault(name, []).append(f"{module}:{getattr(node, 'lineno', 0)}")

    # -- openers and the lexical cover ---------------------------------------------------------

    def opens(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        if self._is_authorize(node):
            return True
        rec = self.sc.rec_of.get(id(node))
        return rec is not None and rec.target in self.makers

    def _param_call(self, node: ast.AST, unit: ws.Fn) -> str | None:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            for root in unit.nodes:
                if node.func.id in ws.params_of(root):
                    return node.func.id
        return None

    @staticmethod
    def _reassigned(unit: ws.Fn, name: str) -> bool:
        for root in unit.nodes:
            for node in ws.own(root):
                if (
                    isinstance(node, ast.Name)
                    and node.id == name
                    and isinstance(node.ctx, ast.Store)
                ):
                    return True
        return False

    def _guard_ok(self, test: ast.AST, param: str) -> bool:
        return (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == param
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.IsNot)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None
        )

    def _item_scoped(self, expr: ast.AST, unit: ws.Fn) -> bool:
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            for root in unit.nodes:  # a parameter or local named like an opener is not that opener
                if expr.func.id in ws.params_of(root) or self._reassigned(unit, expr.func.id):
                    return False
        if self.opens(expr):
            return True
        if isinstance(
            expr, ast.IfExp
        ):  # `with scope_for(ids) if scope_for is not None else nullcontext():`
            p = self._param_call(expr.body, unit)
            other = expr.orelse
            plain = isinstance(other, ast.Call) and _bare(other) == "nullcontext"
            return (
                p is not None
                and plain
                and self._guard_ok(expr.test, p)
                and not self._reassigned(unit, p)
                and self._param_always_scope(unit, p)
            )
        return False

    def _param_always_scope(self, unit: ws.Fn, param: str) -> bool:
        calls = self._tied(unit)
        if not calls or self._untied(unit) or self.refs.get(unit.bare):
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
        """The call is in the body of a `with` that opens a scope (inside its own function only), and it
        runs there: a generator, a coroutine, a generator expression or a closure runs later."""
        rec = self.sc.rec_of.get(id(call))
        if rec is not None and rec.target in self.deferred:
            return False
        prev: ast.AST = call
        cur = self.sc.parent_of.get(id(call))
        while cur is not None and not isinstance(cur, BOUNDARY):
            if isinstance(cur, ast.With | ast.AsyncWith) and prev in cur.body:
                if any(self._item_scoped(item.context_expr, unit) for item in cur.items):
                    return True
            prev, cur = cur, self.sc.parent_of.get(id(cur))
        return False

    # -- the roads -------------------------------------------------------------------------------

    def _tied(self, unit: ws.Fn) -> list[ws.Rec]:
        return list(self.sc.by_target.get(unit.ident, []))

    def _untied(self, unit: ws.Fn) -> list[ws.Rec]:
        return [r for r in self.sc.unknown_by_bare.get(unit.bare, []) if r.unit is not unit]

    def start(self, unit: ws.Fn) -> str:
        """Why this unit is the start of a road nobody can read (empty: it is called, by name, only)."""
        for root in unit.nodes:
            if getattr(root, "decorator_list", None):
                return "it is decorated (registered by something else)"
        if self.refs.get(unit.bare):
            return f"its name is used without a call at {self.refs[unit.bare][0]}"
        if self._untied(unit):
            return (
                f"a call by its name that is tied to nothing, in {self._untied(unit)[0].unit.ident}"
            )
        if not self._tied(unit):
            return "nobody calls it"
        return ""

    def open_road(self, unit: ws.Fn) -> str:
        """The first reason some road reaches the unit without a scope (empty: every road passes one)."""
        seen = {unit.ident}
        todo = [unit]
        while todo:
            cur = todo.pop()
            why = self.start(cur)
            if why:
                return f"{cur.ident}: {why}"
            sites = self._tied(cur)
            bare = [r for r in sites if not self.covered(r.node, r.unit)]
            if not bare:
                continue
            outside = [r for r in bare if r.unit.ident not in seen]
            if not outside and len(bare) == len(sites):
                return f"{cur.ident}: only a cycle calls it"
            for rec in outside:
                seen.add(rec.unit.ident)
                todo.append(rec.unit)
        return ""

    # -- the verdict ------------------------------------------------------------------------------

    def hit(self, unit: ws.Fn, governed: frozenset[str]) -> dict[str, list[ast.AST]]:
        """governed table -> the calls of this unit that write it (directly or through a trigger)."""
        out: dict[str, list[ast.AST]] = {}
        for call, table in unit.write_calls:
            for t in ({table} & governed) | self.closure.get(table, set()):
                out.setdefault(t, []).append(call)
        return out

    def writers(self, governed: frozenset[str]) -> dict[str, ws.Fn]:
        out = {}
        for i, u in sorted(self.sc.funcs.items()):
            reached = set(u.writes)
            for t in u.writes:
                reached |= self.closure.get(t, set())
            if reached & governed:
                out[i] = u
        return out

    def judge(self, governed: frozenset[str]) -> tuple[dict[str, list[str]], dict[str, str]]:
        """({writer: the governed tables it is PENDING for}, {writer: why it is UNRESOLVABLE})."""
        pending: dict[str, list[str]] = {}
        refused: dict[str, str] = {}
        for ident, unit in self.writers(governed).items():
            calls = self.hit(unit, governed)
            wanted = set(unit.writes)
            for t in unit.writes:
                wanted |= self.closure.get(t, set())
            wanted &= governed
            for t in sorted(wanted):
                mine = calls.get(t, [])
                placed = {table for _call, table in unit.write_calls}
                lost = {
                    x
                    for x in unit.unplaced | (unit.writes - placed)
                    if t in ({x} & governed) | self.closure.get(x, set())
                }
                if lost or unit.forwards:
                    refused[ident] = (
                        "a write whose place in the function cannot be told "
                        "(a forwarded text, or a text only the second net read)"
                    )
                    continue
                if mine and all(self.covered(c, unit) for c in mine):
                    continue
                if self.open_road(unit):
                    pending.setdefault(ident, []).append(t)
        return pending, refused

    def pairs(self, governed: frozenset[str]) -> set[str]:
        """The PENDING pairs, as the lines of the pinned file: `module::function | table`."""
        return {f"{i} | {t}" for i, ts in self.judge(governed)[0].items() for t in ts}

    def reached(self, governed: frozenset[str]) -> set[str]:
        """The governed tables some function writes, directly or through a trigger."""
        out: set[str] = set()
        for unit in self.writers(governed).values():
            for t in unit.writes:
                out |= ({t} & governed) | self.closure.get(t, set())
        return out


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


PAIR = re.compile(r"^[\w./-]+\.py::[\w.<>]+ \| \w+$")


def parse_lines(raw: bytes, name: str) -> list[str]:
    """The records of a pinned list, under the rules of the growth check: LF only, a blank line (space,
    tab, vertical tab, form feed only) is ignored, and everything else must be a clean record: no comment,
    no BOM, no space around it, no line of Unicode space only."""
    if b"\r" in raw:
        raise ValueError(f"{name}: a carriage return")
    text = raw.decode("utf-8")
    out = []
    for no, line in enumerate(text.split("\n"), 1):
        if line.strip(" \t\r\v\f") == "":
            continue
        if line != line.strip() or line.startswith("#") or "\ufeff" in line:
            raise ValueError(
                f"{name}: line {no} is not a clean record (a comment, a BOM or space around it)"
            )
        out.append(line)
    return out


def read_lines(path: Path) -> list[str]:
    return parse_lines(path.read_bytes(), path.name)


def unknown_tables(
    sc: ws.Scanner, sources: dict[str, str], known: frozenset[str]
) -> dict[str, set[str]]:
    """Tables a function writes that no catalogue list holds: {table: the modules that write it}. A TEMP
    table of its own module is not one, unless a statement names it `main.<table>`."""
    out: dict[str, set[str]] = {}
    for unit in sc.funcs.values():
        temp = {t.lower() for t in TEMP_TABLE.findall(sources.get(unit.module, ""))}
        for table in unit.writes:
            if table not in known and (table not in temp or table in unit.main_writes):
                out.setdefault(table, set()).add(unit.module)
    return out


def _strings(tree: ast.AST) -> list[str]:
    return [
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def other_database_problems(sc: ws.Scanner, table: str, file: str, module: str) -> list[str]:
    """The proof that a table belongs to another database file of its module (empty: proven)."""
    tree = sc.trees.get(module)
    if tree is None:
        return [f"table {table}: the module {module} is not in the package"]
    strings = _strings(tree)
    out: list[str] = []
    if not any(file == s or s.endswith("/" + file) for s in strings):
        out.append(f"table {table}: {module} holds no string constant for the database file {file}")
    if not any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "connect"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "sqlite3"
        for n in ast.walk(tree)
    ):
        out.append(f"table {table}: {module} opens no connection of its own (sqlite3.connect)")
    create = re.compile(rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{re.escape(table)}\b", re.I)
    if not any(create.search(s) for s in strings):
        out.append(
            f"table {table}: {module} has no CREATE TABLE for it in a string (database {file})"
        )
    if any(table in u.main_writes for u in sc.funcs.values() if u.module == module):
        out.append(f"table {table}: a statement of {module} names it main.{table}")
    return out


def check(
    sc: ws.Scanner,
    sources: dict[str, str],
    governed: frozenset[str],
    known: frozenset[str],
    pending_lines: list[str],
    other_lines: list[str],
    generic: frozenset[str],
    closure: dict[str, set[str]] | None = None,
) -> list[str]:
    """The problems of WRITE_INVENTORY (empty: it holds)."""
    found: list[str] = []
    for unit in sc.funcs.values():  # refuse, never skip
        if unit.problems and unit.ident not in generic:
            found.append(f"WRITE_INVENTORY: cannot read {unit.ident}: {unit.problems[0]}")
    roads = Roads(sc, closure)
    for ident, why in sorted(roads.bad_makers.items()):
        found.append(f"WRITE_INVENTORY: {ident} returns a scope on some paths only ({why})")
    _pending, refused = roads.judge(governed)
    for ident, why in sorted(refused.items()):
        found.append(f"WRITE_INVENTORY: cannot place a governed write in {ident}: {why}")
    for table in sorted(governed - roads.reached(governed)):
        found.append(
            f"governed table {table}: no function that writes it is found (refuse, never skip)"
        )
    now = roads.pairs(governed)
    names = [x for x in pending_lines]
    for line in sorted(set(names)):
        if not PAIR.match(line):
            found.append(f"pending list line needs `module::function | table`: {line[:80]}")
        if names.count(line) > 1:
            found.append(f"pending list names {line} {names.count(line)} times")
    listed = set(names)
    for pair in sorted(now - listed):
        found.append(f"pending writer not on the list (scope its road or ask for the line): {pair}")
    for pair in sorted(listed - now):
        found.append(f"listed as pending but it is scoped or gone (delete the line): {pair}")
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
        else:
            found += other_database_problems(sc, table, file, module)
    return found


# -- the bites: each plants one miss in a small fixture and the check must name it ---------------

GOVERNED_FX = frozenset({"tickets"})
KNOWN_FX = GOVERNED_FX | {"zz_known"}
WRITE = "tx.execute('UPDATE tickets SET status = ? WHERE id = ?', (1, t))"
SCOPE = "def scope(tx):\n    return authorize(tx, (), ())\n"
# a scoped writer of the governed table in its own module: a fixture of one writer always has a governed table that is written
ANCHOR = (
    "def zz_scope(tx):\n    return authorize(tx, (), ())\n"
    "def zz_move(tx, t):\n    with zz_scope(tx):\n        tx.execute('UPDATE tickets SET a = 1')\n"
)
INS = f"def ins(tx, t):\n    {WRITE}\n"
GOOD = "def good(tx):\n    with scope(tx):\n        ins(tx, 1)\n"
SHARED = SCOPE + INS + GOOD
PARAM = (
    "from contextlib import nullcontext\n"
    "def renum(tx, t, scope_for=None):\n"
    "    with scope_for(t) if scope_for is not None else nullcontext():\n"
    f"        {WRITE}\n" + SCOPE
)
NULL = "from contextlib import nullcontext\n"
OTHER = "capped | write-boundary.db | rec.py"
REC = (
    "import sqlite3\nFILE = 'write-boundary.db'\n"
    "def open_db(p):\n    return sqlite3.connect(p)\n"
    "SCHEMA = 'CREATE TABLE IF NOT EXISTS capped (a)'\n"
    "def put(c):\n    c.execute('INSERT INTO capped VALUES (1)')\n"
)
TRIG = {"zz_known": {"tickets"}}  # a write to zz_known reaches the governed table through a trigger


class Case(NamedTuple):
    label: str
    modules: dict[str, str]
    needle: str = ""  # a problem that must hold this text; "" means no problem at all
    pending: tuple[str, ...] = ()
    other: tuple[str, ...] = ()
    generic: frozenset[str] = frozenset()
    closure: dict[str, set[str]] | None = None
    governed: frozenset[str] = GOVERNED_FX
    known: frozenset[str] = KNOWN_FX


def _w(**modules: str) -> dict[str, str]:
    return modules


def _pend(w: str, t: str = "tickets") -> str:
    return f"{w} | {t}"


CASES: list[Case] = [
    Case(
        "a scoped writer holds",
        _w(
            w=SCOPE
            + f"def move(tx, t):\n    with scope(tx):\n        {WRITE}\ndef route(tx):\n    move(tx, 1)\n"
        ),
    ),
    Case("a new pending writer", _w(w=f"def raw(tx, t):\n    {WRITE}\n"), "not on the list"),
    Case(
        "a pending line of a scoped writer",
        _w(w=SCOPE + f"def move(tx, t):\n    with scope(tx):\n        {WRITE}\n"),
        "scoped or gone",
        pending=(_pend("w.py::move"),),
    ),
    Case(
        "a pending line of a writer that is gone",
        _w(w=SCOPE),
        "scoped or gone",
        pending=(_pend("w.py::gone"),),
    ),
    Case(
        "a pending pair named twice, with the count",
        _w(w=f"def raw(tx, t):\n    {WRITE}\n"),
        "2 times",
        pending=(_pend("w.py::raw"),) * 2,
    ),
    Case(
        "two writers on one pending line",
        _w(w=f"def a(tx, t):\n    {WRITE}\ndef b(tx, t):\n    {WRITE}\n"),
        "needs `module::function | table`",
        pending=("w.py::a w.py::b | tickets",),
    ),
    Case(
        "a pending line without its table",
        _w(w=f"def raw(tx, t):\n    {WRITE}\n"),
        "needs `module::function | table`",
        pending=("w.py::raw",),
    ),
    Case(
        "a writer pinned for another table does not pass for this one",
        _w(w=f"def raw(tx, t):\n    {WRITE}\n    tx.execute('UPDATE zz_new SET a = 1')\n"),
        "w.py::raw | zz_new",
        pending=(_pend("w.py::raw"),),
        governed=GOVERNED_FX | {"zz_new"},
        known=KNOWN_FX | {"zz_new"},
    ),
    # roads
    Case("one road in a scope holds", _w(w=SHARED)),
    Case(
        "a second road without a scope",
        _w(w=SHARED + "def other(tx):\n    ins(tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "a road through a caller that is itself open",
        _w(w=SHARED + "def mid(tx):\n    ins(tx, 3)\ndef top(tx):\n    mid(tx)\n"),
        "w.py::ins",
    ),
    Case(
        "a call tied to nothing is a road",
        _w(w=SHARED + "def far(tx, svc):\n    svc.ins(tx, 4)\n"),
        "w.py::ins",
    ),
    Case(
        "a callback reference (db.write(ins))",
        _w(w=SHARED + "def route(db):\n    db.write(ins)\n"),
        "w.py::ins",
    ),
    Case(
        "functools.partial",
        _w(
            w="from functools import partial\n"
            + SHARED
            + "def route(db, tx):\n    job = partial(ins, tx, 2)\n    db.run(job)\n"
        ),
        "w.py::ins",
    ),
    Case(
        "a dispatch dict",
        _w(w=SHARED + "HANDLERS = {'ins': ins}\ndef route(tx, k):\n    HANDLERS[k](tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "a variable alias",
        _w(w=SHARED + "def route(tx):\n    fn = ins\n    fn(tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "to_thread",
        _w(w=SHARED + "async def route(tx):\n    await asyncio.to_thread(ins, tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "a decorated route that is also called once in a scope",
        _w(w=SCOPE + f"@router.post('/x')\ndef ins(tx, t):\n    {WRITE}\n" + GOOD),
        "w.py::ins",
    ),
    Case(
        "a reference from another module",
        _w(w=SHARED, r="from w import ins\ndef route(db):\n    db.write(ins)\n"),
        "w.py::ins",
    ),
    Case(
        "getattr by constant name",
        _w(w=SHARED + "import w\ndef route(tx):\n    getattr(w, 'ins')(tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "a star import call is a road",
        _w(w=SHARED, r="from w import *\ndef route(tx):\n    ins(tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "a module attribute call is a road",
        _w(w=SHARED, r="import w\ndef route(tx):\n    w.ins(tx, 2)\n"),
        "w.py::ins",
    ),
    Case(
        "an unrelated dict.update in a scope hides a route",
        _w(
            w=SCOPE
            + f"def update(tx, t):\n    {WRITE}\ndef misc(tx, d):\n    with scope(tx):\n        d.update({{'a': 1}})\n"
        ),
        "w.py::update",
    ),
    Case(
        "an unrelated set.add in a scope, another module",
        _w(
            w=f"def add(tx, t):\n    {WRITE}\n",
            x="from q import authorize\ndef misc(tx, seen):\n    with authorize(tx, (), ()):\n        seen.add(1)\n",
        ),
        "w.py::add",
    ),
    Case(
        "a caller that calls itself",
        _w(w=INS + "def walk(tx, n):\n    ins(tx, n)\n    if n:\n        walk(tx, n - 1)\n"),
        "w.py::ins",
    ),
    Case(
        "a writer that calls itself",
        _w(w=f"def ins(tx, n):\n    {WRITE}\n    if n:\n        ins(tx, n - 1)\n"),
        "w.py::ins",
    ),
    Case(
        "mutual recursion",
        _w(
            w=INS
            + "def a(tx, n):\n    ins(tx, n)\n    b(tx, n)\ndef b(tx, n):\n    if n:\n        a(tx, n - 1)\n"
        ),
        "w.py::ins",
    ),
    Case(
        "method recursion through self",
        _w(
            w=f"class Svc:\n    def ins(self, tx, n):\n        {WRITE}\n    def walk(self, tx, n):\n        self.ins(tx, n)\n        if n:\n            self.walk(tx, n - 1)\n"
        ),
        "Svc.ins",
    ),
    Case(
        "a subclass override that is not the one called in the scope",
        _w(
            w=SCOPE
            + f"class Base:\n    def ins(self, tx, t):\n        pass\n    def go(self, tx):\n        with scope(tx):\n            self.ins(tx, 1)\nclass Sub(Base):\n    def ins(self, tx, t):\n        {WRITE}\n"
        ),
        "Sub.ins",
    ),
    Case(
        "a method called on an unknown receiver in a scope, and nothing else",
        _w(
            w=SCOPE
            + f"class Svc:\n    def ins(self, tx, t):\n        {WRITE}\ndef misc(tx, svc):\n    with scope(tx):\n        svc.ins(tx, 1)\n"
        ),
        "Svc.ins",
    ),
    Case("a module-level write", _w(w="tx.execute('UPDATE tickets SET a = 1')\n"), "<module>"),
    Case(
        "a constructor that writes, made in a scope only",
        _w(
            w=SCOPE
            + f"class Job:\n    def __init__(self, tx, t):\n        {WRITE}\ndef route(tx):\n    with scope(tx):\n        Job(tx, 1)\n"
        ),
        "Job.__init__",
    ),
    Case(
        "a conditional def, one of them unscoped",
        _w(
            w=SCOPE
            + INS
            + "if X:\n    def good(tx):\n        with scope(tx):\n            ins(tx, 1)\nelse:\n    def good(tx):\n        ins(tx, 1)\n"
        ),
        "w.py::ins",
    ),
    Case(
        "a scope as the second with-item holds",
        _w(
            w=SCOPE
            + INS
            + "def route(tx):\n    with open('f') as f, scope(tx):\n        ins(tx, 1)\n"
        ),
    ),
    # the lexical cover
    Case(
        "a write beside the scope, not in it",
        _w(w=SCOPE + f"def m(tx, t):\n    with scope(tx):\n        pass\n    {WRITE}\n"),
        "w.py::m",
    ),
    Case(
        "a write in the with-item, not its body",
        _w(
            w=SCOPE
            + "def m(tx, t):\n    with tx.execute('UPDATE tickets SET a = 1'), scope(tx):\n        pass\n"
        ),
        "w.py::m",
    ),
    Case(
        "a write in a nested function of the scope",
        _w(
            w=SCOPE
            + f"def m(tx, t):\n    with scope(tx):\n        def inner():\n            {WRITE}\n"
        ),
        "inner",
    ),
    Case(
        "a closure made in the scope and called after",
        _w(
            w=SCOPE
            + f"def route(tx, t):\n    with scope(tx):\n        def inner():\n            {WRITE}\n    inner()\n"
        ),
        "inner",
    ),
    Case(
        "a closure called in the scope and returned",
        _w(
            w=SCOPE
            + f"def route(tx, t):\n    def inner():\n        {WRITE}\n    with scope(tx):\n        inner()\n    return inner\n"
        ),
        "inner",
    ),
    Case(
        "a lambda that calls the writer in a scope",
        _w(
            w=SHARED
            + "def route(db, tx):\n    with scope(tx):\n        db.write(lambda tx2: ins(tx2, 1))\n"
        ),
        "w.py::ins",
    ),
    Case(
        "an opener in another branch",
        _w(
            w=SCOPE
            + f"def m(tx, t, c):\n    if c:\n        with scope(tx):\n            pass\n    else:\n        {WRITE}\n"
        ),
        "w.py::m",
    ),
    Case(
        "a write in finally after the with",
        _w(
            w=SCOPE
            + f"def m(tx, t):\n    try:\n        with scope(tx):\n            pass\n    finally:\n        {WRITE}\n"
        ),
        "w.py::m",
    ),
    Case(
        "one write in the scope and one beside",
        _w(w=SCOPE + f"def m(tx, t):\n    with scope(tx):\n        {WRITE}\n    {WRITE}\n"),
        "w.py::m",
    ),
    Case(
        "a generator expression made in the scope, run after",
        _w(
            w=SCOPE
            + INS
            + "def route(tx, ts):\n    with scope(tx):\n        jobs = (ins(tx, t) for t in ts)\n    list(jobs)\n"
        ),
        "w.py::ins",
    ),
    Case(
        "a coroutine made in the scope, awaited after",
        _w(
            w=SCOPE
            + f"async def ins(tx, t):\n    {WRITE}\nasync def route(tx):\n    with scope(tx):\n        job = ins(tx, 1)\n    await job\n"
        ),
        "w.py::ins",
    ),
    Case(
        "a generator writer called in the scope, iterated after",
        _w(
            w=SCOPE
            + f"def ins(tx, ts):\n    for t in ts:\n        {WRITE}\n        yield t\ndef route(tx):\n    with scope(tx):\n        it = ins(tx, [1])\n    return list(it)\n"
        ),
        "w.py::ins",
    ),
    # openers
    Case(
        "a maker with a branch that is not a scope",
        _w(
            w=NULL
            + "def scope(tx, actor):\n    if actor is None:\n        return nullcontext()\n    return authorize(tx, (), ())\n"
            + f"def m(tx, t, actor):\n    with scope(tx, actor):\n        {WRITE}\n"
        ),
        "returns a scope on some paths only",
    ),
    Case(
        "a maker whose bare return is the journal-off one holds",
        _w(
            w=NULL
            + "def scope(tx):\n    if not tx.write_journal_on:\n        return nullcontext()\n    return authorize(tx, (), ())\n"
            + f"def m(tx, t):\n    with scope(tx):\n        {WRITE}\n"
        ),
    ),
    Case(
        "a maker that can fall off its end",
        _w(
            w="def scope(tx, c):\n    if c:\n        return authorize(tx, (), ())\n"
            + f"def m(tx, t, c):\n    with scope(tx, c):\n        {WRITE}\n"
        ),
        "returns a scope on some paths only",
    ),
    Case(
        "authorize of another object",
        _w(w=f"def m(tx, t, oauth):\n    with oauth.authorize(t):\n        {WRITE}\n"),
        "w.py::m",
    ),
    Case(
        "a parameter named like a module maker",
        _w(w=SCOPE + f"def m(tx, t, scope):\n    with scope(tx):\n        {WRITE}\n"),
        "w.py::m",
    ),
    Case(
        "a scope passed as a lambda by every caller",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"),
    ),
    Case(
        "a caller that passes no scope",
        _w(
            w=PARAM
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\ndef b(tx):\n    renum(tx, 2)\n"
        ),
        "w.py::renum",
    ),
    Case(
        "a caller that passes a name, not a lambda",
        _w(w=PARAM + "def a(tx, s):\n    renum(tx, 1, s)\n"),
        "w.py::renum",
    ),
    Case(
        "a call with **kwargs",
        _w(w=PARAM + "def a(tx, kw):\n    renum(tx, 1, **kw)\n"),
        "w.py::renum",
    ),
    Case(
        "the condition is another test",
        _w(
            w=NULL
            + f"def renum(tx, t, scope_for, on):\n    with scope_for(t) if on else nullcontext():\n        {WRITE}\n"
            + SCOPE
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx), False)\n"
        ),
        "w.py::renum",
    ),
    Case(
        "the parameter is reassigned in the body",
        _w(
            w=NULL
            + f"def renum(tx, t, scope_for=None):\n    scope_for = None\n    with scope_for(t) if scope_for is not None else nullcontext():\n        {WRITE}\n"
            + SCOPE
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"
        ),
        "w.py::renum",
    ),
    Case(
        "the scope parameter function is also a callback",
        _w(
            w=PARAM
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\ndef b(db):\n    db.write(renum)\n"
        ),
        "w.py::renum",
    ),
    # the places of the writes
    Case(
        "a governed write only the second net sees, beside a scoped one",
        _w(
            w=SCOPE
            + f"def m(tx, t, run):\n    with scope(tx):\n        {WRITE}\n    run('DELETE FROM tickets WHERE id = 1')\n"
        ),
        "cannot place a governed write",
    ),
    Case(
        "a helper with two forwarded texts, one outside the scope",
        _w(
            w=SCOPE
            + "def run2(tx, a, b):\n    with scope(tx):\n        tx.execute(a)\n    tx.execute(b)\ndef route(tx):\n    run2(tx, 'SELECT 1', 'UPDATE tickets SET a = 1')\n"
        ),
        "cannot place a governed write",
    ),
    # tables
    Case(
        "a table in no list",
        _w(w="def f(tx):\n    tx.execute('UPDATE zz_unknown SET a = 1')\n" + ANCHOR),
        "zz_unknown",
    ),
    Case(
        "a catalogue table that no list needs",
        _w(w="def f(tx):\n    tx.execute('UPDATE zz_known SET a = 1')\n" + ANCHOR),
    ),
    Case(
        "a temp table of its own module",
        _w(
            w="T = 'CREATE TEMP TABLE zz_tmp (a)'\ndef f(c):\n    c.execute('INSERT INTO zz_tmp VALUES (1)')\n"
            + ANCHOR
        ),
    ),
    Case(
        "a temp table made in another module",
        _w(
            w="def f(c):\n    c.execute('INSERT INTO zz_tmp VALUES (1)')\n" + ANCHOR,
            x="T = 'CREATE TEMP TABLE zz_tmp (a)'\n",
        ),
        "zz_tmp",
    ),
    Case(
        "a temp name written as main.<table>",
        _w(
            w="T = 'CREATE TEMP TABLE zz_new (a)'\ndef f(c):\n    c.execute('INSERT INTO main.zz_new VALUES (1)')\n"
            + ANCHOR
        ),
        "zz_new",
    ),
    Case(
        "a governed table with no writer",
        _w(w=ANCHOR),
        "no function that writes it",
        governed=GOVERNED_FX | {"agent_actions"},
        known=KNOWN_FX | {"agent_actions"},
    ),
    Case(
        "a governed table reached only through a trigger, unscoped",
        _w(w="def f(tx):\n    tx.execute('UPDATE zz_known SET a = 1')\n" + ANCHOR),
        "w.py::f | tickets",
        closure=TRIG,
    ),
    Case(
        "a governed table reached only through a trigger, listed",
        _w(w="def f(tx):\n    tx.execute('UPDATE zz_known SET a = 1')\n" + ANCHOR),
        pending=(_pend("w.py::f"),),
        closure=TRIG,
    ),
    # other databases
    Case("an other-database table on its line", _w(rec=REC, w=ANCHOR), other=(OTHER,)),
    Case("an other-database table without its line", _w(rec=REC, w=ANCHOR), "capped"),
    Case(
        "an other-database line nobody writes",
        _w(w=ANCHOR),
        "not written by any function",
        other=(OTHER,),
    ),
    Case(
        "an other-database line for the wrong module",
        _w(rec=REC, w=ANCHOR),
        "the list says",
        other=("capped | write-boundary.db | other.py",),
    ),
    Case(
        "an other-database file that no string names",
        _w(rec=REC, w=ANCHOR),
        "no string constant for the database file",
        other=("capped | irrelevant.db | rec.py",),
    ),
    Case(
        "an other-database table with no CREATE TABLE",
        _w(rec=REC.replace("CREATE TABLE IF NOT EXISTS capped", "SOMETHING capped"), w=ANCHOR),
        "no CREATE TABLE",
        other=(OTHER,),
    ),
    Case(
        "a CREATE TABLE only in a comment",
        _w(
            rec=REC.replace(
                "SCHEMA = 'CREATE TABLE IF NOT EXISTS capped (a)'", "# CREATE TABLE capped (a)"
            ),
            w=ANCHOR,
        ),
        "no CREATE TABLE",
        other=(OTHER,),
    ),
    Case(
        "an other-database module with no connection of its own",
        _w(rec=REC.replace("sqlite3.connect(p)", "p"), w=ANCHOR),
        "no connection of its own",
        other=(OTHER,),
    ),
    Case(
        "an other-database table also written as main.<table>",
        _w(
            rec=REC + "def bad(c):\n    c.execute('INSERT INTO main.capped VALUES (1)')\n", w=ANCHOR
        ),
        "names it main.capped",
        other=(OTHER,),
    ),
    Case(
        "a table made at run time on the main connection, invented file",
        _w(
            w="def mk(tx):\n    tx.execute('CREATE TABLE IF NOT EXISTS zz_side (a)')\ndef f(tx):\n    tx.execute('INSERT INTO zz_side VALUES (1)')\n"
            + ANCHOR
        ),
        "no string constant for the database file",
        other=("zz_side | whatever.db | w.py",),
    ),
    Case(
        "an other-database line of the wrong shape",
        _w(rec=REC, w=ANCHOR),
        "needs `table",
        other=("capped | write-boundary.db",),
    ),
    # unreadable SQL
    Case(
        "SQL that cannot be read",
        _w(w="def f(tx, q):\n    tx.execute(q)\n" + ANCHOR),
        "cannot read w.py::f",
    ),
    Case(
        "SQL that cannot be read, on the generic list",
        _w(w="def f(tx, q):\n    tx.execute(q)\n" + ANCHOR),
        generic=frozenset({"w.py::f"}),
    ),
]

# the readers of the pinned lists: bytes, and the text the error must hold ("": they read)
READER_CASES: list[tuple[str, bytes, str]] = [
    ("a clean list", b"w.py::a | tickets\nw.py::b | tickets\n", ""),
    ("no final newline", b"w.py::a | tickets", ""),
    ("a blank line is ignored like the growth check does", b"w.py::a | tickets\n\n \t\n", ""),
    ("a comment line", b"# c\nw.py::a | tickets\n", "not a clean record"),
    ("an indented comment", b" # c\nw.py::a | tickets\n", "not a clean record"),
    ("a line of Unicode space only", b"\xc2\xa0\nw.py::a | tickets\n", "not a clean record"),
    ("a BOM", b"\xef\xbb\xbfw.py::a | tickets\n", "not a clean record"),
    ("space around a record", b"w.py::a | tickets \n", "not a clean record"),
    ("a carriage return", b"w.py::a | tickets\r\n", "carriage return"),
]


IMPORT = "from crewhub_loops.domain.write_journal import authorize\n"
JOURNAL = "def authorize(tx, actions, footprint):\n    pass\n"


def fixture_scan(modules: dict[str, str]) -> tuple[ws.Scanner, dict[str, str]]:
    """Each module that calls a bare `authorize(` imports the real one (a module of its own, as in the
    package); a module that imports another `authorize`, or calls `x.authorize(`, is left alone."""
    sc = ws.Scanner()
    sources = {"domain/write_journal.py": JOURNAL}
    for name, text in modules.items():
        plain = "authorize(" in text.replace(".authorize(", "") and "import authorize" not in text
        sources[f"{name}.py"] = (IMPORT + text) if plain else text
    for module, text in sources.items():
        sc.add_module(module, text)
    sc.analyse()
    return sc, sources


def run_case(case: Case) -> list[str]:
    """The problems of one case; [] when it did what it says (a needle must be named, none: clean)."""
    modules = dict(case.modules)
    if (
        "zz_move" not in "".join(modules.values())
        and "tickets" in case.governed
        and "rec" not in modules
    ):
        pass  # a case that writes the governed table itself needs no anchor
    sc, sources = fixture_scan(modules)
    problems = check(
        sc,
        sources,
        case.governed,
        case.known,
        list(case.pending),
        list(case.other),
        case.generic,
        case.closure,
    )
    if case.needle:
        return (
            []
            if any(case.needle in p for p in problems)
            else [f"{case.label}: not seen ({problems})"]
        )
    return [f"{case.label}: {p}" for p in problems]


def run_reader(case: tuple[str, bytes, str]) -> list[str]:
    label, raw, needle = case
    try:
        parse_lines(raw, "list.txt")
    except ValueError as e:
        return [] if needle and needle in str(e) else [f"{label}: refused for another reason ({e})"]
    return [] if not needle else [f"{label}: not refused"]


def bites() -> list[str]:
    return [p for c in CASES for p in run_case(c)] + [
        p for r in READER_CASES for p in run_reader(r)
    ]
