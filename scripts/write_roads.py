"""CL-853 B3a: WRITE_INVENTORY, the roads of the governed writers (the reading half of the check).

A GOVERNED WRITER is a function that writes a governed table, directly or through a trigger of the
migrated schema (`write_scan` finds the writes). The unit judged is a PAIR: (writer, governed table).

SCOPED is never inferred. A pair is SCOPED only when it has a line in `scripts/write-scoped-writers.txt`
(`writer | table | caller | maker`, `-` for none) and the line HOLDS: with `-` as the caller, every write of
the pair stands lexically in a `with authorize(tx, ...)` on the SAME transaction name in the SAME function
(`authorize` tied to `domain/write_journal.py::authorize`). With a caller, the writer is an undecorated
module-level function with exactly ONE tied call (in the named caller) and NO other reference of its name
anywhere in the package (a callback, a table, `getattr`, an import under another name, an import in another
module, a call tied to nothing); the caller passes one transaction, a parameter never assigned or bound once
by `with ... as`, to a `with` that opens the scope (`authorize`, or the named maker) and to the writer. The
writer may take its scope as a callable parameter (`with scope_for(ids) if scope_for is not None else
nullcontext()`, the parameter with no other use): then the caller passes a lambda that only calls the named
maker on that transaction. A maker is an undecorated module-level function whose every return is
`authorize(<its transaction parameter>, ...)` (one bare return allowed: `if not tx.write_journal_on: return
nullcontext()`), with exactly one reference. Every other governed pair is PENDING, listed in
`scripts/write-pending-writers.txt` (`module::function | table`); the road analysis decides only who is a
writer. A write text that no execution call of its function runs, or whose place cannot be told, is refused
(one named text of the journal is the exception). A governed table with no writer found is a problem.

Both lists equal what the scanner finds (a new, a stale or a duplicate line is named); their line counts
are ceilings the growth check guards, and the readers here refuse what that check would count differently.
`scripts/write-other-databases.txt` (`module::function | table | database file`) names, per FUNCTION, the
tables written that are in no catalogue list because they live in another SQLite file of the program. Each
is proven: the module holds the file name as a string constant, opens its own `sqlite3.connect`, makes the
table with a `CREATE TABLE` in a string constant, writes it nowhere as `main.<table>`, and the connection
the function writes on is traced inside the module (a parameter whose every caller is in the module, or a
module attribute that is set only to None or to the module's own connection).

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


class Scoped(NamedTuple):
    """One line of `write-scoped-writers.txt`: `writer | table | caller | maker` (`-` when there is none)."""

    writer: str
    table: str
    caller: str
    maker: str


NONE = "-"
UNIT_ID = r"[\w./-]+\.py::[\w.<>]+"
SCOPED_LINE = re.compile(rf"^({UNIT_ID}) \| (\w+) \| ({UNIT_ID}|-) \| ({UNIT_ID}|-)$")


def parse_scoped(lines: list[str]) -> tuple[dict[tuple[str, str], Scoped], list[str]]:
    out: dict[tuple[str, str], Scoped] = {}
    problems: list[str] = []
    for line in lines:
        m = SCOPED_LINE.match(line)
        if not m:
            problems.append(f"scoped line needs `writer | table | caller | maker` ('-' for none): {line[:80]}")
            continue
        entry = Scoped(*m.groups())
        if (entry.writer, entry.table) in out:
            problems.append(f"scoped list names {entry.writer} | {entry.table} twice")
        elif entry.caller == NONE and entry.maker != NONE:
            problems.append(f"scoped line has a maker and no caller: {line[:80]}")
        else:
            out[(entry.writer, entry.table)] = entry
    return out, problems


class Roads:
    """What is certain about a governed write. SCOPED is never inferred: it needs a line of the scoped list
    and holds only when the write stands lexically in a `with authorize(tx, ...)` on the SAME tx in the SAME
    function, or (the named caller form) the writer has exactly ONE caller and no other reference anywhere,
    and that caller passes one tx to a `with` that opens the scope (`authorize`, or the named maker) and to
    the writer. A name the proof leans on (the transaction in the maker, the caller and the writer; the maker's and the
writer's own name in the caller) is never bound again in those functions, by any kind of binding (a store,
`for`, `with ... as`, `except ... as`, a pattern capture, a walrus, `del`, `global`, an import, a nested def or a
parameter of that name), and a writer in the caller form takes no `*args` or `**kwargs`. A function-level
import of the writer or the maker is a reference. Everything else that writes a governed table is PENDING; the road analysis decides only who
    is a writer."""

    def __init__(
        self,
        scanner: ws.Scanner,
        closure: dict[str, set[str]] | None = None,
        scoped: dict[tuple[str, str], Scoped] | None = None,
    ) -> None:
        self.sc = scanner
        self.closure = closure or {}
        self.scoped = scoped or {}
        self.makers: set[str] = set()
        self.bad_makers: dict[str, str] = {}
        self.deferred: set[str] = set()
        self._scan_units()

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

    def _is_authorize(self, call: ast.AST) -> bool:
        if not isinstance(call, ast.Call):
            return False
        rec = self.sc.rec_of.get(id(call))
        return _bare(call) == OPENER and rec is not None and rec.target == OPENER_UNIT

    def _maker_problem(self, unit: ws.Fn, returns: list[ast.Return]) -> str:
        """A maker is an undecorated module-level function that returns `authorize(<its tx parameter>, ...)`
        on every path; the one bare return allowed is `if not <tx>.write_journal_on: return nullcontext()`."""
        if len(unit.nodes) != 1 or unit.cls or ".<locals>." in unit.name:
            return "not a single module-level function"
        if getattr(unit.nodes[0], "decorator_list", None) or unit.ident in self.deferred:
            return "decorated, a generator or a coroutine"
        tx = _first_param(unit)
        if tx is None:
            return "no parameter for the transaction"
        if self._bindings(unit, tx):
            return f"{tx} is assigned or bound again in the maker"
        for r in returns:
            v = r.value
            if isinstance(v, ast.Call) and self._is_authorize(v):
                if not (v.args and isinstance(v.args[0], ast.Name) and v.args[0].id == tx):
                    return f"line {r.lineno}: the scope is not opened on its own {tx}"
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
                and isinstance(parent.test.operand.value, ast.Name)
                and parent.test.operand.value.id == tx
                and r in parent.body
            )
            if not off:
                return f"line {r.lineno}: a return that is not a scope"
        last = unit.nodes[0].body[-1] if hasattr(unit.nodes[0], "body") else None
        if not isinstance(last, ast.Return):
            return "its last statement is not a return of a scope"
        return ""

    # -- the lexical reading ----------------------------------------------------------------------

    @staticmethod
    def _bindings(unit: ws.Fn, name: str) -> list[ast.AST]:
        """Every place the function (all its frames) binds `name` other than as its own parameter: a store,
        a delete, a walrus, a `for` or `with ... as` or `except ... as` target, a pattern capture, an import,
        a nested def or class of that name, `global` or `nonlocal`, and a parameter of a nested function or
        lambda."""
        out: list[ast.AST] = []
        for root in unit.nodes:
            own_args = (
                {id(a) for a in ast.walk(root.args) if isinstance(a, ast.arg)}
                if isinstance(root, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
                else set()
            )
            for n in ast.walk(root):
                hit = (
                    (isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store | ast.Del))
                    or (isinstance(n, ast.ExceptHandler) and n.name == name)
                    or (isinstance(n, ast.MatchAs | ast.MatchStar) and n.name == name)
                    or (isinstance(n, ast.MatchMapping) and n.rest == name)
                    or (isinstance(n, ast.alias) and (n.asname or n.name.split(".")[0]) == name)
                    or (
                        isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                        and n.name == name
                        and n is not root
                    )
                    or (isinstance(n, ast.Global | ast.Nonlocal) and name in n.names)
                    or (isinstance(n, ast.arg) and n.arg == name and id(n) not in own_args)
                )
                if hit:
                    out.append(n)
        return out

    def _reassigned(self, unit: ws.Fn, name: str) -> bool:
        return bool(self._bindings(unit, name))

    @staticmethod
    def _uses(unit: ws.Fn, name: str) -> int:
        return sum(
            isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
            for root in unit.nodes
            for n in ws.own(root)
        )

    def _withs(self, node: ast.AST) -> list[ast.AST]:
        """The `with` items whose body holds the node, inside its own function only (a nested function, a
        lambda, a class or a generator expression runs later or elsewhere)."""
        out: list[ast.AST] = []
        prev: ast.AST = node
        cur = self.sc.parent_of.get(id(node))
        while cur is not None and not isinstance(cur, BOUNDARY):
            if isinstance(cur, ast.With | ast.AsyncWith) and prev in cur.body:
                out.extend(item.context_expr for item in cur.items)
            prev, cur = cur, self.sc.parent_of.get(id(cur))
        return out

    @staticmethod
    def _arg_name(call: ast.AST) -> str:
        if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Name):
            return call.args[0].id
        return ""

    @staticmethod
    def _receiver(call: ast.AST) -> str:
        f = call.func if isinstance(call, ast.Call) else None
        return f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""

    def _param_scope(self, unit: ws.Fn, item: ast.AST) -> str:
        """`scope_for(ids) if scope_for is not None else nullcontext()` -> `scope_for`, when the parameter
        is never assigned and has no other use (empty: it is not that form)."""
        if not (isinstance(item, ast.IfExp) and isinstance(item.body, ast.Call)):
            return ""
        f = item.body.func
        t = item.test
        other = item.orelse
        if not (
            isinstance(f, ast.Name)
            and isinstance(t, ast.Compare)
            and isinstance(t.left, ast.Name)
            and t.left.id == f.id
            and len(t.ops) == 1
            and isinstance(t.ops[0], ast.IsNot)
            and isinstance(t.comparators[0], ast.Constant)
            and t.comparators[0].value is None
            and isinstance(other, ast.Call)
            and _bare(other) == "nullcontext"
            and f.id in ws.params_of(unit.nodes[0])
        ):
            return ""
        if self._reassigned(unit, f.id) or self._uses(unit, f.id) != 2:
            return ""
        return f.id

    def _tied(self, unit: ws.Fn) -> list[ws.Rec]:
        return list(self.sc.by_target.get(unit.ident, []))

    def _untied(self, unit: ws.Fn) -> list[ws.Rec]:
        return [r for r in self.sc.unknown_by_bare.get(unit.bare, []) if r.unit is not unit]

    def _single(self, unit: ws.Fn) -> str:
        """Empty when the function is a module-level function with exactly ONE tied call and no other
        reference of its name anywhere (a call by its name tied to nothing, a callback, a table, getattr)."""
        if len(unit.nodes) != 1 or unit.cls or ".<locals>." in unit.name:
            return "not a single module-level function"
        if getattr(unit.nodes[0], "decorator_list", None):
            return "decorated"
        if unit.ident in self.deferred:
            return "a generator or a coroutine"
        tied = self._tied(unit)
        if len(tied) != 1:
            return f"{len(tied)} callers tied to it, not exactly one"
        if self._untied(unit):
            return f"a call by its name tied to nothing, in {self._untied(unit)[0].unit.ident}"
        use = next(
            iter(
                self.sc.name_uses.get(("name", unit.bare), [])
                + self.sc.name_uses.get(("attr", unit.bare), [])
                + self.sc.name_uses.get(("importas", unit.bare), [])
            ),
            None,
        )
        if use is not None:
            return f"its name is used without a call, or imported under another name, at {use[0]}:{use[1]}"
        return ""

    def _imports_elsewhere(self, unit: ws.Fn, home: str) -> str:
        """An `import` of the function's name anywhere but the module of its one caller."""
        for module, line in self.sc.name_uses.get(("import", unit.bare), []):
            if module != home:
                return f"imported in {module}:{line}"
        for module, line in self.sc.name_uses.get(("localimport", unit.bare), []):
            return f"imported inside a function at {module}:{line}"
        return ""

    # -- the verdict ------------------------------------------------------------------------------

    def hit(self, unit: ws.Fn, governed: frozenset[str]) -> dict[str, list[ast.AST]]:
        """governed table -> the calls of this unit that write it (directly or through a trigger)."""
        out: dict[str, list[ast.AST]] = {}
        for call, table in unit.write_calls:
            for t in ({table} & governed) | ws.through(self.closure, unit, table, call):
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

    def verify(self, unit: ws.Fn, calls: list[ast.AST], line: Scoped) -> str:
        """Why the line does not hold (empty: it holds)."""
        if len(unit.nodes) != 1 or unit.ident in self.deferred:
            return "the writer is defined twice, or is a generator or a coroutine"
        if not calls:
            return "no call of the writer writes that table"
        tx = _first_param(unit)
        for c in calls:
            if not self._receiver(c):
                return "a write whose receiver is not a plain name"
        if line.caller == NONE:
            for c in calls:
                name = self._receiver(c)
                if self._reassigned(unit, name):
                    return f"{name} is assigned again in the writer"
                if not any(self._is_authorize(i) and self._arg_name(i) == name for i in self._withs(c)):
                    return f"a write that does not stand in `with authorize({name}, ...)` of this function"
            return ""
        return self._caller_form(unit, calls, line, tx)

    def _caller_form(self, unit: ws.Fn, calls: list[ast.AST], line: Scoped, tx: str | None) -> str:
        if tx is None or self._reassigned(unit, tx):
            return "the writer has no transaction parameter, or assigns it again"
        sig = unit.nodes[0].args
        if sig.vararg is not None or sig.kwarg is not None:
            return "the writer takes *args or **kwargs"
        if any(self._receiver(c) != tx for c in calls):
            return "a write that is not on the writer's own transaction parameter"
        why = self._single(unit)
        if why:
            return f"the writer must have exactly one caller and no other reference: {why}"
        rec = self._tied(unit)[0]
        if rec.unit.ident != line.caller:
            return f"its one caller is {rec.unit.ident}, the line says {line.caller}"
        caller = rec.unit
        elsewhere = self._imports_elsewhere(unit, caller.module)
        if elsewhere:
            return f"the writer must have exactly one caller and no other reference: {elsewhere}"
        if len(caller.nodes) != 1 or caller.ident in self.deferred or not isinstance(rec.node, ast.Call):
            return "the caller is defined twice, or is a generator or a coroutine"
        for bare in {unit.bare, line.maker.rsplit("::", 1)[-1] if line.maker != NONE else ""} - {""}:
            if self._bindings(caller, bare) or bare in ws.params_of(caller.nodes[0]):
                return f"the caller binds the name {bare} itself (a parameter, an import, a local)"
        if any(isinstance(a, ast.Starred) for a in rec.node.args) or any(k.arg is None for k in rec.node.keywords):
            return "the writer is called with * or ** arguments"
        x = self._arg_name(rec.node)
        if not x or not self._one_binding(caller, x):
            return "the caller does not pass one transaction, bound once (a parameter or `with ... as`), to the writer"
        guards = {self._param_scope(unit, i) for c in calls for i in self._withs(c)} - {""}
        if guards:
            if len(guards) != 1 or not all(
                any(self._param_scope(unit, i) in guards for i in self._withs(c)) for c in calls
            ):
                return "the writes do not all stand under one guarded scope parameter"
            return self._lambda_form(unit, rec, caller, x, guards.pop(), line)
        for item in self._withs(rec.node):
            if self._opens(item, line) and self._arg_name(item) == x:
                return self._maker_single(line, caller.module)
        return "the writer's call does not stand in a `with` that opens the scope on the same transaction"

    def _one_binding(self, unit: ws.Fn, name: str) -> bool:
        """The name is a parameter never assigned, or it is assigned exactly once and by `with ... as name`:
        so one object is meant wherever it is used in the function."""
        stores = [
            n
            for root in unit.nodes
            for n in ws.own(root)
            if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
        ]
        found = self._bindings(unit, name)
        if name in ws.params_of(unit.nodes[0]):
            return not found
        return (
            len(stores) == 1
            and found == stores
            and isinstance(self.sc.parent_of.get(id(stores[0])), ast.withitem)
        )

    def _opens(self, item: ast.AST, line: Scoped) -> bool:
        if line.maker == NONE:
            return self._is_authorize(item)
        rec = self.sc.rec_of.get(id(item))
        return rec is not None and rec.target == line.maker and line.maker in self.makers

    def _lambda_form(self, unit: ws.Fn, rec: ws.Rec, caller: ws.Fn, x: str, param: str, line: Scoped) -> str:
        if line.maker == NONE:
            return "a scope handed as a callable needs the maker named in the line"
        sig = unit.nodes[0].args
        names = [a.arg for a in [*sig.posonlyargs, *sig.args]]
        if param not in names:
            return "the scope parameter is keyword-only"
        shift = 0
        arg: ast.AST | None = next((k.value for k in rec.node.keywords if k.arg == param), None)
        index = names.index(param) - shift
        if arg is None and 0 <= index < len(rec.node.args):
            arg = rec.node.args[index]
        if not (isinstance(arg, ast.Lambda) and isinstance(arg.body, ast.Call)):
            return "the caller does not pass a lambda for the scope parameter"
        if not self._opens(arg.body, line) or self._arg_name(arg.body) != x:
            return "the lambda does not open the named maker on the caller's transaction"
        if sum(isinstance(n, ast.Call) for n in ast.walk(arg)) != 1 + sum(
            isinstance(n, ast.Call) for a in arg.body.args for n in ast.walk(a)
        ) + sum(isinstance(n, ast.Call) for k in arg.body.keywords for n in ast.walk(k.value)):
            return "the lambda does more than call the maker"
        return self._maker_single(line, caller.module)

    def _maker_single(self, line: Scoped, caller_module: str) -> str:
        if line.maker == NONE:
            return ""
        unit = self.sc.funcs.get(line.maker)
        if unit is None or line.maker not in self.makers:
            return f"{line.maker} is not a maker ({self.bad_makers.get(line.maker, 'no such function')})"
        why = self._single(unit)
        if not why:
            why = self._imports_elsewhere(unit, caller_module)
        return f"the maker must have exactly one caller and no other reference: {why}" if why else ""

    def judge(
        self, governed: frozenset[str]
    ) -> tuple[dict[str, list[str]], dict[str, str], list[str], set[tuple[str, str]]]:
        """({writer: the governed tables it is PENDING for}, {writer: why it is UNRESOLVABLE}, the problems
        of the scoped lines, the pairs that hold as SCOPED)."""
        pending: dict[str, list[str]] = {}
        refused: dict[str, str] = {}
        broken: list[str] = []
        held: set[tuple[str, str]] = set()
        for ident, unit in self.writers(governed).items():
            calls = self.hit(unit, governed)
            wanted = set(unit.writes)
            for t in unit.writes:
                wanted |= ws.through(self.closure, unit, t)
            wanted &= governed
            for t in sorted(wanted):
                placed = {table for _call, table in unit.write_calls}
                lost = {
                    x
                    for x in unit.unplaced | (unit.writes - placed)
                    if t in ({x} & governed) | ws.through(self.closure, unit, x)
                }
                if lost or unit.forwards:
                    refused[ident] = (
                        "a write whose place in the function cannot be told "
                        "(a forwarded text, or a text only the second net read)"
                    )
                    continue
                line = self.scoped.get((ident, t))
                if line is None:
                    pending.setdefault(ident, []).append(t)
                    continue
                why = self.verify(unit, calls.get(t, []), line)
                if why:
                    broken.append(f"scoped line {ident} | {t} does not hold: {why}")
                else:
                    held.add((ident, t))
        return pending, refused, broken, held

    def pairs(self, governed: frozenset[str]) -> set[str]:
        """The PENDING pairs, as the lines of the pinned file: `module::function | table`."""
        return {f"{i} | {t}" for i, ts in self.judge(governed)[0].items() for t in ts}

    def reached(self, governed: frozenset[str]) -> set[str]:
        """The governed tables some function writes, directly or through a trigger."""
        out: set[str] = set()
        for unit in self.writers(governed).values():
            for t in unit.writes:
                out |= ({t} & governed) | ws.through(self.closure, unit, t)
        return out


def _first_param(unit: ws.Fn) -> str | None:
    names = ws.params_of(unit.nodes[0]) if unit.nodes else []
    if unit.cls and names[:1] in (["self"], ["cls"]):
        names = names[1:]
    return names[0] if names else None


def parse_other(lines: list[str]) -> tuple[dict[tuple[str, str], str], list[str]]:
    """`module::function | table | database file` -> {(function, table): database file}."""
    out: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    for line in lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts) or not re.match(rf"^{UNIT_ID}$", parts[0]):
            problems.append(
                f"other-database line needs `module::function | table | database file`: {line[:80]}"
            )
        elif (parts[0], parts[1]) in out:
            problems.append(f"other-database list names {parts[0]} | {parts[1]} twice")
        else:
            out[(parts[0], parts[1])] = parts[2]
    return out, problems


PAIR = re.compile(rf"^{UNIT_ID} \| \w+$")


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
) -> dict[tuple[str, str], ws.Fn]:
    """Tables a function writes that no catalogue list holds: {(function, table): the function}. A TEMP
    table of its own module is not one, unless a statement names it `main.<table>`."""
    out: dict[tuple[str, str], ws.Fn] = {}
    for unit in sc.funcs.values():
        temp = {t.lower() for t in TEMP_TABLE.findall(sources.get(unit.module, ""))}
        for table in unit.writes:
            if table not in known and (table not in temp or table in unit.main_writes):
                out[(unit.ident, table)] = unit
    return out


def _strings(tree: ast.AST) -> list[str]:
    return [
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _connect_makers(sc: ws.Scanner, module: str) -> set[str]:
    """The functions of the module that open a connection of their own (`sqlite3.connect(...)`)."""
    out = set()
    for unit in sc.funcs.values():
        if unit.module != module:
            continue
        for root in unit.nodes:
            for n in ws.own(root):
                f = n.func if isinstance(n, ast.Call) else None
                if (
                    isinstance(f, ast.Attribute)
                    and f.attr == "connect"
                    and isinstance(f.value, ast.Name)
                    and f.value.id == "sqlite3"
                ):
                    out.add(unit.bare)
    return out


def _handle_problems(sc: ws.Scanner, unit: ws.Fn, table: str) -> list[str]:
    """Where the connection a function writes the table on comes from, traced inside the module: a
    parameter (every caller is in the module, tied, and nothing else names the function), or a local that
    holds a module attribute which the module sets only to None or to a function that opens its own
    connection. Anything else cannot be proven."""
    out: list[str] = []
    names = ws.params_of(unit.nodes[0]) if len(unit.nodes) == 1 else []
    makers = _connect_makers(sc, unit.module)
    for call, t in unit.write_calls:
        if t != table:
            continue
        f = call.func if isinstance(call, ast.Call) else None
        name = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
        if not name:
            out.append(f"{unit.ident}: a write whose connection is not a plain name")
            continue
        if name in names:
            tied = sc.by_target.get(unit.ident, [])
            outside = [r for r in tied if r.unit.module != unit.module]
            unknown = [r for r in sc.unknown_by_bare.get(unit.bare, []) if r.unit is not unit]
            uses = sc.name_uses.get(("name", unit.bare), []) + sc.name_uses.get(("attr", unit.bare), [])
            if not tied or outside or unknown or uses or _registered(unit):
                out.append(f"{unit.ident}: the connection is a parameter and a caller is outside the module or unread")
            continue
        sources = _attr_sources(unit, name)
        if not sources:
            out.append(f"{unit.ident}: where the connection {name} comes from cannot be told")
            continue
        for attr in sources:
            for module_unit in sc.funcs.values():
                if module_unit.module != unit.module:
                    continue
                for root in module_unit.nodes:
                    for n in ws.own(root):
                        if isinstance(n, ast.Assign) and any(
                            isinstance(t2, ast.Attribute) and t2.attr == attr for t2 in n.targets
                        ):
                            v = n.value
                            if not (
                                (isinstance(v, ast.Constant) and v.value is None)
                                or (isinstance(v, ast.Call) and _bare(v) in makers)
                            ):
                                out.append(f"{module_unit.ident}: sets {attr} to something that is not its own connection")
    return out


def _registered(unit: ws.Fn) -> bool:
    """Decorated by something other than `staticmethod` or `classmethod` (a registration)."""
    return any(
        not (isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod"))
        for n in unit.nodes
        for d in getattr(n, "decorator_list", [])
    )


def _attr_sources(unit: ws.Fn, name: str) -> set[str]:
    """`conn = self._conn` -> {"_conn"}: the attributes a local is assigned from (empty if anything else)."""
    out: set[str] = set()
    for root in unit.nodes:
        for n in ws.own(root):
            targets: list[ast.AST] = []
            value: ast.AST | None = None
            if isinstance(n, ast.Assign):
                targets, value = list(n.targets), n.value
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                targets, value = [n.target], n.value
            if not any(isinstance(t, ast.Name) and t.id == name for t in targets):
                continue
            if isinstance(value, ast.Attribute):
                out.add(value.attr)
            else:
                return set()
    return out


def other_database_problems(
    sc: ws.Scanner, table: str, file: str, unit: ws.Fn, others: dict[tuple[str, str], str]
) -> list[str]:
    """The proof that a function writes a table that belongs to another database file of its module
    (empty: proven)."""
    module = unit.module
    tree = sc.trees.get(module)
    if tree is None:
        return [f"table {table}: the module {module} is not in the package"]
    strings = _strings(tree)
    out: list[str] = []
    if not any(file == s or s.endswith("/" + file) for s in strings):
        out.append(f"table {table}: {module} holds no string constant for the database file {file}")
    if not _connect_makers(sc, module):
        out.append(f"table {table}: {module} opens no connection of its own (sqlite3.connect)")
    create = re.compile(rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{re.escape(table)}\b", re.I)
    if not any(create.search(s) for s in strings):
        out.append(
            f"table {table}: {module} has no CREATE TABLE for it in a string (database {file})"
        )
    if any(table in u.main_writes for u in sc.funcs.values() if u.module == module):
        out.append(f"table {table}: a statement of {module} names it main.{table}")
    out += [f"table {table}: {p}" for p in _handle_problems(sc, unit, table)]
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
    scoped_lines: list[str] | None = None,
    triggers: list[str] | None = None,
) -> list[str]:
    """The problems of WRITE_INVENTORY (empty: it holds)."""
    found: list[str] = list(triggers or [])  # a trigger whose write target cannot be read is a problem
    for unit in sc.funcs.values():  # refuse, never skip
        if unit.problems and unit.ident not in generic:
            found.append(f"WRITE_INVENTORY: cannot read {unit.ident}: {unit.problems[0]}")
    scoped, scoped_problems = parse_scoped(list(scoped_lines or []))
    found += scoped_problems
    roads = Roads(sc, closure, scoped)
    for ident, why in sorted(roads.bad_makers.items()):
        found.append(f"WRITE_INVENTORY: {ident} returns a scope on some paths only ({why})")
    _pending, refused, broken, held = roads.judge(governed)
    found += broken
    for ident, why in sorted(refused.items()):
        found.append(f"WRITE_INVENTORY: cannot place a governed write in {ident}: {why}")
    for pair in sorted(set(scoped) - held - {(i, t) for i, ts in _pending.items() for t in ts}):
        if not any(f"{pair[0]} | {pair[1]}" in b for b in broken) and pair[0] not in refused:
            found.append(f"scoped line names a pair that is not a governed writer pair (delete it): {pair[0]} | {pair[1]}")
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
    for key in sorted(set(seen) - set(other)):
        found.append(f"table {key[1]} (written in {key[0]}) is in no list")
    for key in sorted(set(other) - set(seen)):
        found.append(
            f"other-database line {key[0]} | {key[1]} is not a write of that function (delete the line)"
        )
    for key in sorted(set(seen) & set(other)):
        found += other_database_problems(sc, key[1], other[key], seen[key], other)
    return found


# -- the bites: each plants one miss in a small fixture and the check must name it ---------------

GOVERNED_FX = frozenset({"tickets"})
KNOWN_FX = GOVERNED_FX | {"zz_known"}
WRITE = "tx.execute('UPDATE tickets SET status = ? WHERE id = ?', (1, t))"
SCOPE = "def scope(tx):\n    return authorize(tx, (), ())\n"
# a scoped writer of the governed table in its own module: a fixture of one writer always has a governed table that is written
ANCHOR = (
    "def zz_move(tx, t):\n    with authorize(tx, (), ()):\n        tx.execute('UPDATE tickets SET a = 1')\n"
)
INS = f"def ins(tx, t):\n    {WRITE}\n"
LEX = f"def lex(tx, t):\n    with authorize(tx, (), ()):\n        {WRITE}\n"
S_LEX = "w.py::lex | tickets | - | -"
S_CALLER = "w.py::ins | tickets | w.py::route | -"
MAKER = "def scope(tx):\n    if not tx.write_journal_on:\n        return nullcontext()\n    return authorize(tx, (), ())\n"
ROUTE = "def route(tx):\n    with authorize(tx, (), ()):\n        ins(tx, 1)\n"
S_MAKER = "w.py::ins | tickets | w.py::route | w.py::scope"
S_LAMBDA = "w.py::renum | tickets | w.py::a | w.py::scope"
RECATTR = (
    "import sqlite3\nFILE = 'write-boundary.db'\n"
    "def open_db(p):\n    return sqlite3.connect(p)\n"
    "SCHEMA = 'CREATE TABLE IF NOT EXISTS capped (a)'\n"
    "class R:\n    def start(self, p):\n        self._conn = open_db(p)\n"
    "    def stop(self):\n        self._conn = None\n"
    "    def put(self):\n        c = self._conn\n        c.execute('INSERT INTO capped VALUES (1)')\n"
)
RECSTATIC = (
    "import sqlite3\nFILE = 'write-boundary.db'\n"
    "def open_db(p):\n    return sqlite3.connect(p)\n"
    "SCHEMA = 'CREATE TABLE IF NOT EXISTS capped (a)'\n"
    "class R:\n    @staticmethod\n    def put(c):\n        c.execute('INSERT INTO capped VALUES (1)')\n"
    "    def run(self, p):\n        self.put(open_db(p))\n"
)
GOOD = "def good(tx):\n    with scope(tx):\n        ins(tx, 1)\n"
SHARED = SCOPE + INS + GOOD
PARAM = (
    "from contextlib import nullcontext\n"
    "def renum(tx, t, scope_for=None):\n"
    "    with scope_for(t) if scope_for is not None else nullcontext():\n"
    f"        {WRITE}\n" + SCOPE
)
NULL = "from contextlib import nullcontext\n"
OTHER = "rec.py::put | capped | write-boundary.db"
REC = (
    "import sqlite3\nFILE = 'write-boundary.db'\n"
    "def open_db(p):\n    return sqlite3.connect(p)\n"
    "SCHEMA = 'CREATE TABLE IF NOT EXISTS capped (a)'\n"
    "def put(c):\n    c.execute('INSERT INTO capped VALUES (1)')\n"
    "def run(p):\n    put(open_db(p))\n"
)
TRIG = {"zz_known": {"tickets"}}  # a write to zz_known reaches the governed table through a trigger


class Case(NamedTuple):
    label: str
    modules: dict[str, str]
    needle: str = ""  # a problem that must hold this text; "" means no problem at all
    pending: tuple[str, ...] = ()
    other: tuple[str, ...] = ()
    scoped: tuple[str, ...] = ()  # lines of the scoped list: `writer | table | caller | maker`
    triggers: tuple[str, ...] = ()  # what `trigger_problems` said of the migrated schema
    generic: frozenset[str] = frozenset()
    closure: dict[str, set[str]] | None = None
    governed: frozenset[str] = GOVERNED_FX
    known: frozenset[str] = KNOWN_FX


def _w(**modules: str) -> dict[str, str]:
    return modules


def _pend(w: str, t: str = "tickets") -> str:
    return f"{w} | {t}"


CASES: list[Case] = [
    Case("a lexically scoped writer holds", _w(w=LEX), scoped=(S_LEX,)),
    Case("a new pending writer", _w(w=f"def raw(tx, t):\n    {WRITE}\n"), "not on the list"),
    Case(
        "a pending line of a scoped writer",
        _w(w=LEX),
        "scoped or gone",
        pending=(_pend("w.py::lex"),),
        scoped=(S_LEX,),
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
    Case("one road in a scope is not enough: a scoped line is", _w(w=SHARED), "w.py::ins"),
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
        _w(w=INS + "def route(tx):\n    with open('f') as f, authorize(tx, (), ()):\n        ins(tx, 1)\n"),
        scoped=(S_CALLER,),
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
        _w(w=NULL + MAKER + INS + "def top(tx):\n    with scope(tx):\n        ins(tx, 1)\n"),
        scoped=("w.py::ins | tickets | w.py::top | w.py::scope",),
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
        "a scope passed as a lambda by its one caller holds",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"),
        scoped=("w.py::renum | tickets | w.py::a | w.py::scope",),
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
        "is not a write of that function",
        other=(OTHER,),
    ),
    Case(
        "an other-database line for the wrong module",
        _w(rec=REC, w=ANCHOR),
        "is not a write of that function",
        other=("other.py::put | capped | write-boundary.db",),
    ),
    Case(
        "an other-database file that no string names",
        _w(rec=REC, w=ANCHOR),
        "no string constant for the database file",
        other=("rec.py::put | capped | irrelevant.db",),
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
        other=("w.py::f | zz_side | whatever.db",),
    ),
    Case(
        "an other-database line of the wrong shape",
        _w(rec=REC, w=ANCHOR),
        "needs `module::function | table | database file`",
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
    # -- the scoped list: SCOPED is never inferred (the round-2 shapes) ----------------------------
    Case("a lexical writer without its scoped line is pending", _w(w=LEX), "w.py::lex | tickets"),
    Case(
        "a write beside the with, not in it",
        _w(w=f"def lex(tx, t):\n    with authorize(tx, (), ()):\n        pass\n    {WRITE}\n"),
        "does not stand in `with authorize(tx",
        scoped=(S_LEX,),
    ),
    Case(
        "a with on another transaction",
        _w(w=f"def lex(tx, t, other):\n    with authorize(other, (), ()):\n        {WRITE}\n"),
        "does not stand in `with authorize(tx",
        scoped=(S_LEX,),
    ),
    Case(
        "a maker where only authorize counts for a lexical line",
        _w(w=NULL + MAKER + f"def lex(tx, t):\n    with scope(tx):\n        {WRITE}\n"),
        "does not stand in",
        scoped=(S_LEX,),
    ),
    Case(
        "authorize of another object",
        _w(w=f"def lex(tx, t, oauth):\n    with oauth.authorize(tx):\n        {WRITE}\n"),
        "does not stand in",
        scoped=(S_LEX,),
    ),
    Case(
        "the transaction assigned again after the with is opened",
        _w(w=f"def lex(tx, t, o):\n    with authorize(tx, (), ()):\n        tx = o\n        {WRITE}\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "a write in a closure inside the with",
        _w(w=f"def lex(tx, t):\n    with authorize(tx, (), ()):\n        def inner():\n            {WRITE}\n        return inner\n"),
        "w.py::lex.<locals>.inner",
        scoped=(S_LEX,),
    ),
    Case(
        "a write in a generator expression inside the with",
        _w(w="def lex(tx, t):\n    with authorize(tx, (), ()):\n        return list(tx.execute('UPDATE tickets SET a = 1') for _ in t)\n"),
        "not stand in",
        scoped=(S_LEX,),
    ),
    Case(
        "a generator writer, the scope open across the yields",
        _w(w=f"def lex(tx, t):\n    with authorize(tx, (), ()):\n        yield 1\n        {WRITE}\n"),
        "generator or a coroutine",
        scoped=(S_LEX,),
    ),
    Case(
        "a coroutine writer",
        _w(w=f"async def lex(tx, t):\n    with authorize(tx, (), ()):\n        {WRITE}\n"),
        "generator or a coroutine",
        scoped=(S_LEX,),
    ),
    Case(
        "a write whose receiver is not a plain name",
        _w(w="def lex(self, t):\n    with authorize(self.tx, (), ()):\n        self.tx.execute('UPDATE tickets SET a = 1')\n"),
        "not a plain name",
        scoped=("w.py::lex | tickets | - | -",),
    ),
    Case(
        "a scoped line for a pair that writes nothing",
        _w(w=SCOPE),
        "not a governed writer pair",
        scoped=("w.py::gone | tickets | - | -",),
    ),
    Case(
        "a scoped line for another table than the writer's",
        _w(w=LEX),
        "w.py::lex | tickets",
        scoped=("w.py::lex | zz_known | - | -",),
    ),
    Case("a scoped line named twice", _w(w=LEX), "twice", scoped=(S_LEX, S_LEX)),
    Case(
        "a scoped line with a maker and no caller",
        _w(w=LEX),
        "a maker and no caller",
        scoped=("w.py::lex | tickets | - | w.py::scope",),
    ),
    Case(
        "a scoped line of the wrong shape",
        _w(w=LEX),
        "needs `writer | table | caller | maker`",
        scoped=("w.py::lex | tickets",),
    ),
    # the caller form: exactly one caller, no other reference, one transaction
    Case(
        "the caller form holds",
        _w(w=INS + ROUTE),
        scoped=(S_CALLER,),
    ),
    Case(
        "the caller form, the transaction made by `with ... as`",
        _w(w=INS + "def route(db):\n    with db.write() as tx:\n        with authorize(tx, (), ()):\n            ins(tx, 1)\n"),
        scoped=(S_CALLER,),
    ),
    Case(
        "a second caller of the writer",
        _w(w=INS + ROUTE + "def other(tx):\n    ins(tx, 2)\n"),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    Case(
        "a second caller in another module",
        _w(w=INS + ROUTE, r="import w\ndef other(tx):\n    w.ins(tx, 2)\n"),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    Case(
        "the writer handed to a callback",
        _w(w=INS + ROUTE + "def reg(db):\n    db.write(ins)\n"),
        "used without a call",
        scoped=(S_CALLER,),
    ),
    Case(
        "the writer imported under another name, in another module",
        _w(w=INS + ROUTE, r="from w import ins as run\ndef other(db):\n    db.write(run)\n"),
        "another name",
        scoped=(S_CALLER,),
    ),
    Case(
        "the writer imported by its name in another module",
        _w(w=INS + ROUTE, r="from w import ins\n"),
        "imported in r.py",
        scoped=(S_CALLER,),
    ),
    Case(
        "the writer reached by getattr",
        _w(w=INS + ROUTE + "import w\ndef dyn(tx):\n    getattr(w, 'ins')(tx, 2)\n"),
        "used without a call",
        scoped=(S_CALLER,),
    ),
    Case(
        "the writer in a dispatch table",
        _w(w=INS + ROUTE + "H = {'x': ins}\n"),
        "used without a call",
        scoped=(S_CALLER,),
    ),
    Case(
        "a call by its name tied to nothing",
        _w(w=INS + ROUTE + "def far(tx, svc):\n    svc.ins(tx, 4)\n"),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    Case(
        "the caller on the line is not the caller",
        _w(w=INS + ROUTE),
        "the line says w.py::elsewhere",
        scoped=("w.py::ins | tickets | w.py::elsewhere | -",),
    ),
    Case(
        "the scope on another transaction than the writer's",
        _w(w=INS + "def route(tx, o):\n    with authorize(o, (), ()):\n        ins(tx, 1)\n"),
        "does not stand in a `with`",
        scoped=(S_CALLER,),
    ),
    Case(
        "the call beside the with",
        _w(w=INS + "def route(tx):\n    with authorize(tx, (), ()):\n        pass\n    ins(tx, 1)\n"),
        "does not stand in a `with`",
        scoped=(S_CALLER,),
    ),
    Case(
        "the call inside a lambda in the with (runs later)",
        _w(w=INS + "def route(tx, run):\n    with authorize(tx, (), ()):\n        run(lambda: ins(tx, 1))\n"),
        "the line says",
        scoped=(S_CALLER,),
    ),
    Case(
        "the call inside a closure in the with (runs later)",
        _w(w=INS + "def route(tx, run):\n    with authorize(tx, (), ()):\n        def later():\n            ins(tx, 1)\n        run(later)\n"),
        "the line says",
        scoped=(S_CALLER,),
    ),
    Case(
        "the call with an unpacked argument",
        _w(w=INS + "def route(tx, args):\n    with authorize(tx, (), ()):\n        ins(*args)\n"),
        "* or ** arguments",
        scoped=(S_CALLER,),
    ),
    Case(
        "the caller assigns its transaction twice",
        _w(w=INS + "def route(tx, o):\n    tx = o\n    with authorize(tx, (), ()):\n        ins(tx, 1)\n"),
        "bound once",
        scoped=(S_CALLER,),
    ),
    Case(
        "the caller's transaction made twice by with-as",
        _w(w=INS + "def route(db):\n    with db.write() as tx:\n        pass\n    with db.write() as tx:\n        with authorize(tx, (), ()):\n            ins(tx, 1)\n"),
        "bound once",
        scoped=(S_CALLER,),
    ),
    Case(
        "a writer that writes on another object than its transaction parameter",
        _w(w="def ins(tx, t, o):\n    o.execute('UPDATE tickets SET a = 1')\ndef route(tx, o):\n    with authorize(tx, (), ()):\n        ins(tx, 1, o)\n"),
        "own transaction parameter",
        scoped=(S_CALLER,),
    ),
    Case(
        "a writer method (overridable) in the caller form",
        _w(w=f"class Svc:\n    def ins(self, tx, t):\n        {WRITE}\ndef route(tx, s):\n    with authorize(tx, (), ()):\n        s.ins(tx, 1)\n"),
        "not a single module-level function",
        scoped=("w.py::Svc.ins | tickets | w.py::route | -",),
    ),
    Case(
        "a decorated writer in the caller form",
        _w(w=f"@register\ndef ins(tx, t):\n    {WRITE}\n" + ROUTE),
        "decorated",
        scoped=(S_CALLER,),
    ),
    Case(
        "a writer defined twice",
        _w(w=INS + INS + ROUTE),
        "defined twice",
        scoped=(S_CALLER,),
    ),
    Case(
        "a writer that calls itself",
        _w(w=f"def ins(tx, n):\n    {WRITE}\n    if n:\n        ins(tx, n - 1)\n" + ROUTE),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    Case(
        "the caller form, the maker named on the line",
        _w(w=NULL + MAKER + INS + "def route(tx):\n    with scope(tx):\n        ins(tx, 1)\n"),
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker that is not the one named",
        _w(w=NULL + MAKER + INS + ROUTE),
        "does not stand in a `with`",
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker with a second caller",
        _w(w=NULL + MAKER + INS + "def route(tx):\n    with scope(tx):\n        ins(tx, 1)\ndef more(tx):\n    with scope(tx):\n        pass\n"),
        "the maker must have exactly one caller",
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker handed to a callback",
        _w(w=NULL + MAKER + INS + "def route(tx, db):\n    db.use(scope)\n    with scope(tx):\n        ins(tx, 1)\n"),
        "the maker must have exactly one caller",
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker imported in another module",
        _w(w=NULL + MAKER + INS + "def route(tx):\n    with scope(tx):\n        ins(tx, 1)\n", r="from w import scope\n"),
        "imported in r.py",
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker that opens the scope on another object",
        _w(w=NULL + "def scope(tx, o):\n    if not tx.write_journal_on:\n        return nullcontext()\n    return authorize(o, (), ())\n" + INS + "def route(tx, o):\n    with scope(tx, o):\n        ins(tx, 1)\n"),
        "does not stand in a `with`",
        scoped=(S_MAKER,),
    ),
    Case(
        "a decorated maker",
        _w(w=NULL + "@cache\n" + MAKER + INS + "def route(tx):\n    with scope(tx):\n        ins(tx, 1)\n"),
        "does not stand in a `with`",
        scoped=(S_MAKER,),
    ),
    Case(
        "a maker defined twice (the later one shadows)",
        _w(w=NULL + MAKER + MAKER + INS + "def route(tx):\n    with scope(tx):\n        ins(tx, 1)\n"),
        "does not stand in a `with`",
        scoped=(S_MAKER,),
    ),
    Case(
        "a lambda that takes the transaction as its own parameter",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1, lambda tx: scope(tx))\n"),
        "bound once",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a lambda that opens the scope on another transaction",
        _w(w=PARAM + "def a(tx, o):\n    renum(tx, 1, lambda i: scope(o))\n"),
        "does not open the named maker",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a lambda that does more than call the maker",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx) if i else scope(tx))\n"),
        "does not pass a lambda",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a lambda whose scope call carries a second call",
        _w(w=PARAM + "def a(tx, f):\n    renum(tx, 1, lambda i: scope(f(tx)))\n"),
        "does not open the named maker",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a name passed for the scope parameter, not a lambda",
        _w(w=PARAM + "def a(tx, s):\n    renum(tx, 1, s)\n"),
        "does not pass a lambda",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "no scope passed at all",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1)\n"),
        "does not pass a lambda",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a lambda form with no maker on the line",
        _w(w=PARAM + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"),
        "needs the maker named",
        scoped=("w.py::renum | tickets | w.py::a | -",),
    ),
    Case(
        "the scope parameter used a third time in the writer",
        _w(
            w=NULL
            + MAKER
            + f"def renum(tx, t, scope_for=None):\n    log(scope_for)\n    with scope_for(t) if scope_for is not None else nullcontext():\n        {WRITE}\n"
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"
        ),
        "does not stand in a `with`",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "the scope parameter assigned in the writer",
        _w(
            w=NULL
            + MAKER
            + f"def renum(tx, t, scope_for=None):\n    scope_for = scope_for or None\n    with scope_for(t) if scope_for is not None else nullcontext():\n        {WRITE}\n"
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"
        ),
        "does not stand in a `with`",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "the guard tests another condition",
        _w(
            w=NULL
            + MAKER
            + f"def renum(tx, t, scope_for, on):\n    with scope_for(t) if on else nullcontext():\n        {WRITE}\n"
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx), True)\n"
        ),
        "does not stand in a `with`",
        scoped=(S_LAMBDA,),
    ),
    # -- the writers the scanner must see (every SQL site, the runner, the definition frame) -------
    Case(
        "a write text returned, run by nobody in its function",
        _w(w="def make(tx):\n    return 'UPDATE tickets SET a = 1'\n" + ANCHOR),
        "no execution call of this function runs",
    ),
    Case(
        "a write text handed to another function",
        _w(w="def make(tx, run):\n    run('UPDATE tickets SET a = 1')\n" + ANCHOR),
        "no execution call of this function runs",
    ),
    Case(
        "a write text in a keyword of an execution call",
        _w(w="def f(tx):\n    tx.execute(sql='UPDATE tickets SET a = 1')\n" + ANCHOR),
        "w.py::f | tickets",
    ),
    Case(
        "a write text put in a variable and run",
        _w(w="def f(tx):\n    q = 'UPDATE tickets SET a = 1'\n    tx.execute(q)\n" + ANCHOR),
        "w.py::f | tickets",
    ),
    Case(
        "a write text put in a variable and never run",
        _w(w="def f(tx):\n    q = 'UPDATE tickets SET a = 1'\n    return q\n" + ANCHOR),
        "no execution call of this function runs",
    ),
    Case(
        "a write text as a default of a parameter",
        _w(w="def f(tx, q='UPDATE tickets SET a = 1'):\n    tx.execute(q)\n" + ANCHOR),
        "w.py::f",
    ),
    Case(
        "the journal's runner called with a governed write",
        _w(w="from crewhub_loops.domain.write_journal import _run\ndef f(conn):\n    _run(conn, 'UPDATE tickets SET a = 1')\n" + ANCHOR),
        "w.py::f | tickets",
    ),
    Case(
        "the journal's runner named and not called",
        _w(w="from crewhub_loops.domain.write_journal import _run\ndef f(conn, go):\n    go(_run)\n" + ANCHOR),
        "statement runner that is not a direct call",
    ),
    Case(
        "a write run at definition time, in a default of a nested def",
        _w(w=INS + ROUTE + "def host(tx):\n    def later(a=ins(tx, 2)):\n        pass\n"),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    Case(
        "a write run at definition time, in a decorator of a nested def",
        _w(w=INS + ROUTE + "def host(tx):\n    @ins(tx, 2)\n    def later():\n        pass\n"),
        "exactly one caller",
        scoped=(S_CALLER,),
    ),
    # -- the forwarded text: parameter inference only without a reference road ------------------
    Case(
        "a forwarder called by its name only is read",
        _w(w="def run(tx, q):\n    tx.execute(q)\ndef a(tx):\n    run(tx, 'UPDATE tickets SET a = 1')\n" + ANCHOR),
        "cannot place a governed write in w.py::run",
    ),
    Case(
        "a forwarder with a callback reference is not read",
        _w(w="def run(tx, q):\n    tx.execute(q)\ndef a(tx):\n    run(tx, 'UPDATE tickets SET a = 1')\ndef b(db):\n    db.use(run)\n" + ANCHOR),
        "cannot read w.py::run",
    ),
    Case(
        "a decorated forwarder is not read",
        _w(w="@register\ndef run(tx, q):\n    tx.execute(q)\ndef a(tx):\n    run(tx, 'UPDATE tickets SET a = 1')\n" + ANCHOR),
        "cannot read w.py::run",
    ),
    Case(
        "a collision of another scope is no reference",
        _w(w="def outer(tx):\n    def run(q):\n        tx.execute(q)\n    run('UPDATE tickets SET a = 1')\ndef other(run):\n    return run\n" + ANCHOR),
        "cannot place a governed write in w.py::outer.<locals>.run",
    ),
    Case(
        "an execution method taken as a variable",
        _w(w="def f(tx):\n    q = tx.query\n    q('UPDATE tickets SET a = 1')\n" + ANCHOR),
        "not a direct call",
    ),
    Case(
        "an execution method passed as a callback",
        _w(w="def f(tx, go):\n    go(tx.execute)\n" + ANCHOR),
        "not a direct call",
    ),
    Case(
        "an execution method stored in a dict",
        _w(w="def f(tx):\n    return {'q': tx.query_one}\n" + ANCHOR),
        "not a direct call",
    ),
    Case(
        "an execution method taken by name with getattr",
        _w(w="def f(tx):\n    getattr(tx, 'execute')('UPDATE tickets SET a = 1')\n" + ANCHOR),
        "taken by name",
    ),
    # -- other databases, per function ------------------------------------------------------------
    Case(
        "a second function writes the other-database table without a line",
        _w(rec=REC + "def more(c):\n    c.execute('INSERT INTO capped VALUES (2)')\ndef go(p):\n    more(open_db(p))\n", w=ANCHOR),
        "(written in rec.py::more) is in no list",
        other=(OTHER,),
    ),
    Case(
        "the connection is a parameter and a caller is in another module",
        _w(rec=REC, w=ANCHOR, r="import rec\ndef go(c):\n    rec.put(c)\n"),
        "outside the module or unread",
        other=(OTHER,),
    ),
    Case(
        "the connection is a parameter and the function is handed to a callback",
        _w(rec=REC + "def reg(db):\n    db.use(put)\n", w=ANCHOR),
        "outside the module or unread",
        other=(OTHER,),
    ),
    Case(
        "the connection is a parameter and nobody calls the function",
        _w(rec=REC.replace("def run(p):\n    put(open_db(p))\n", ""), w=ANCHOR),
        "outside the module or unread",
        other=(OTHER,),
    ),
    Case(
        "the connection is held in an attribute the module opens itself",
        _w(rec=RECATTR, w=ANCHOR),
        other=("rec.py::R.put | capped | write-boundary.db",),
    ),
    Case(
        "the connection attribute is set to something that is not the module's own",
        _w(rec=RECATTR.replace("self._conn = open_db(p)", "self._conn = p"), w=ANCHOR),
        "that is not its own connection",
        other=("rec.py::R.put | capped | write-boundary.db",),
    ),
    Case(
        "the connection of a local that comes from a call",
        _w(rec=REC.replace("def put(c):\n    c.execute(", "def put(p):\n    c = make(p)\n    c.execute("), w=ANCHOR),
        "cannot be told",
        other=(OTHER,),
    ),
    Case(
        "a static method is no registration",
        _w(rec=RECSTATIC, w=ANCHOR),
        other=("rec.py::R.put | capped | write-boundary.db",),
    ),
    Case(
        "a registered method is not read as called by its module only",
        _w(rec=RECSTATIC.replace("@staticmethod", "@register"), w=ANCHOR),
        "outside the module or unread",
        other=("rec.py::R.put | capped | write-boundary.db",),
    ),
    Case(
        "the guard tests `is None`, not `is not None`",
        _w(
            w=NULL
            + MAKER
            + f"def renum(tx, t, scope_for=None):\n    with scope_for(t) if scope_for is None else nullcontext():\n        {WRITE}\n"
            + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"
        ),
        "does not stand in a `with`",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a governed write after a string that holds two dashes",
        _w(w="def f(tx):\n    tx.executescript(\"INSERT INTO zz_known VALUES ('--'); UPDATE tickets SET a = 1\")\n" + ANCHOR),
        "w.py::f | tickets",
    ),
    Case(
        "a write in the default of a nested def runs in the enclosing function",
        _w(w="def host(tx):\n    def later(a=tx.execute('UPDATE tickets SET a = 1')):\n        pass\n" + ANCHOR),
        pending=("w.py::host | tickets",),
    ),
    # -- binding stores on the names the proof leans on (one case per kind of binding) ------------
    Case(
        "a maker that assigns its transaction before it opens the scope",
        _w(w=NULL + "def scope(tx, active):\n    tx = active or tx\n    return authorize(tx, (), ())\n" + INS + "def route(tx, active):\n    with scope(tx, active):\n        ins(tx, 1)\n"),
        "bound again in the maker",
        scoped=(S_MAKER,),
    ),
    Case(
        "a caller whose parameter is named like the maker",
        _w(w=NULL + MAKER + INS + "def route(tx, scope=nullcontext):\n    with scope(tx):\n        ins(tx, 1)\n"),
        "binds the name scope itself",
        scoped=(S_MAKER,),
    ),
    Case(
        "a pattern capture that rebinds the authorized transaction",
        _w(w="def lex(tx, t):\n    with authorize(tx, (), ()):\n        match t:\n            case {'tx': tx}:\n                tx.execute('UPDATE tickets SET a = 1')\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "an except target that rebinds the transaction",
        _w(w="def lex(tx, t):\n    with authorize(tx, (), ()):\n        try:\n            pass\n        except ValueError as tx:\n            pass\n        tx.execute('UPDATE tickets SET a = 1')\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "a for target and a walrus that rebind the transaction",
        _w(w="def lex(tx, t):\n    with authorize(tx, (), ()):\n        for tx in t:\n            pass\n        tx.execute('UPDATE tickets SET a = 1')\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "a nested function whose parameter is the transaction name",
        _w(w="def lex(tx, t):\n    with authorize(tx, (), ()):\n        def inner(tx):\n            pass\n        tx.execute('UPDATE tickets SET a = 1')\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "a global statement for the transaction name",
        _w(w="def lex(tx, t):\n    global tx\n    with authorize(tx, (), ()):\n        tx.execute('UPDATE tickets SET a = 1')\n"),
        "assigned again",
        scoped=(S_LEX,),
    ),
    Case(
        "a writer with *ids takes the positional lambda in the variadic",
        _w(w=NULL + MAKER + f"def renum(tx, first, *ids, scope_for=None):\n    with scope_for(ids) if scope_for is not None else nullcontext():\n        {WRITE}\n" + "def a(tx):\n    renum(tx, 1, lambda ids: scope(tx))\n"),
        "takes *args or **kwargs",
        scoped=(S_LAMBDA,),
    ),
    Case(
        "a writer with **kwargs",
        _w(w=INS.replace("def ins(tx, t):", "def ins(tx, t, **kw):") + ROUTE),
        "takes *args or **kwargs",
        scoped=(S_CALLER,),
    ),
    Case(
        "a scope parameter that is keyword-only is never reached by position",
        _w(w=NULL + MAKER + f"def renum(tx, t, *, scope_for=None):\n    with scope_for(t) if scope_for is not None else nullcontext():\n        {WRITE}\n" + "def a(tx):\n    renum(tx, 1, lambda i: scope(tx))\n"),
        "keyword-only",
        scoped=(S_LAMBDA,),
    ),
    # -- a function-level import is a binding and a reference ---------------------------------------
    Case(
        "a function-level import of the writer hides a second caller in the caller's module",
        _w(
            w=INS,
            r="from crewhub_loops.w import ins\ndef route(tx):\n    with authorize(tx, (), ()):\n        ins(tx, 1)\ndef wrapper(tx):\n    from crewhub_loops.w import ins\n    ins(tx, 2)\n",
        ),
        "exactly one caller",
        scoped=("w.py::ins | tickets | r.py::route | -",),
    ),
    Case(
        "a function-level import of the maker",
        _w(
            w=NULL + MAKER + INS,
            r="from crewhub_loops.w import ins\ndef route(tx):\n    from crewhub_loops.w import scope\n    with scope(tx):\n        ins(tx, 1)\n",
        ),
        "binds the name scope itself",
        scoped=("w.py::ins | tickets | r.py::route | w.py::scope",),
    ),
    Case(
        "a trigger whose write target cannot be read",
        _w(w=ANCHOR),
        "write whose target table cannot be read",
        triggers=("trigger mark: a write whose target table cannot be read",),
    ),
    Case(
        "a function-level import of the writer, in a function of the caller's module, that is never called",
        _w(
            w=INS,
            r="from crewhub_loops.w import ins\ndef route(tx):\n    with authorize(tx, (), ()):\n        ins(tx, 1)\ndef spare():\n    from crewhub_loops.w import ins\n",
        ),
        "imported inside a function",
        scoped=("w.py::ins | tickets | r.py::route | -",),
    ),
    Case(
        "a function-level import that makes a same-named wrapper call the writer",
        _w(
            w=INS,
            r="from crewhub_loops import w\ndef ins(tx):\n    from crewhub_loops.w import ins\n    ins(tx, 2)\ndef route(tx):\n    with authorize(tx, (), ()):\n        w.ins(tx, 1)\n",
        ),
        "exactly one caller",
        scoped=("w.py::ins | tickets | r.py::route | -",),
    ),
    Case(
        "a lowercase write text in a constant that nothing runs",
        _w(w="def f(tx):\n    q = 'update tickets set a = 1'\n    return q\n" + ANCHOR),
        "no execution call of this function runs",
    ),
    Case(
        "a CTE whose write carries a formatted conflict clause",
        _w(w="def f(tx, o):\n    tx.execute('WITH p AS (SELECT 1) INSERT{} INTO tickets SELECT * FROM p'.format(o))\n" + ANCHOR),
        "cannot read w.py::f",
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
JOURNAL = "def authorize(tx, actions, footprint):\n    pass\ndef _run(conn, sql, params=()):\n    pass\n"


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
    scoped = list(case.scoped)
    if "def zz_move" in "".join(modules.values()):  # the anchor is lexically scoped, and listed as such
        scoped.append("w.py::zz_move | tickets | - | -")
    problems = check(
        sc,
        sources,
        case.governed,
        case.known,
        list(case.pending),
        list(case.other),
        case.generic,
        case.closure,
        scoped,
        list(case.triggers),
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


# The shapes of the third review that B2b's reader missed: each plants a governed write the scanner must
# see (a write of `tickets`) or refuse. They run against BOTH checks: this one and `check_write_sites`.
SHAPES: list[tuple[str, dict[str, str]]] = [
    (
        "a CTE whose INSERT verb carries a placeholder",
        {"w": "def edit(tx, ignore):\n    sql = 'WITH picked AS (SELECT 1) INSERT{} INTO tickets SELECT * FROM picked'\n    tx.execute(sql.format(' OR IGNORE' if ignore else ''))\n"},
    ),
    (
        "a table parameter reached by an import alias and a callback",
        {
            "w": "def touch(tx, table):\n    tx.execute(f'UPDATE {table} SET status=1')\ndef local(tx):\n    touch(tx, 'zz_known')\n",
            "r": "from crewhub_loops.w import touch as change\ndef edit(tx):\n    callback = change\n    callback(tx, 'tickets')\n",
        },
    ),
    (
        "a table parameter reached by a qualified call",
        {
            "w": "def touch(tx, table):\n    tx.execute(f'UPDATE {table} SET status=1')\ndef local(tx):\n    touch(tx, 'zz_known')\n",
            "r": "import crewhub_loops.w\ndef edit(tx):\n    crewhub_loops.w.touch(tx, 'tickets')\n",
        },
    ),
    (
        "a module constant of the name of a parameter",
        {"w": "table = 'zz_known'\ndef touch(tx, table):\n    tx.execute(f'UPDATE {table} SET status=1')\ndef edit(tx):\n    touch(tx, 'tickets')\n"},
    ),
    (
        "an instance attribute over a class constant",
        {"w": "class Store:\n    table = 'zz_known'\n    def __init__(self, table):\n        self.table = table\n    def touch(self, tx):\n        tx.execute(f'UPDATE {self.table} SET status=1')\ndef edit(tx):\n    Store('tickets').touch(tx)\n"},
    ),
    (
        "a forwarding lambda used in a nested function, lowercase SQL",
        {"w": "def edit(tx):\n    apply = lambda sql: tx.execute(sql)\n    apply('SELECT 1')\n    def finish():\n        apply('update tickets set status=1')\n    finish()\n"},
    ),
    (
        "a function-level import that hides the module's own connection",
        {
            "db/connection.py": "x = 1\n",
            "w": "import sqlite3\nconnection = sqlite3.connect(':memory:')\ndef initialize():\n    from crewhub_loops.db import connection\n    return connection\ndef edit():\n    run = connection.execute\n    run('update tickets set status=1')\n",
        },
    ),
]


def shape_bites() -> list[str]:
    """Each shape must make this check say something about the tree (never a clean result)."""
    out = []
    for label, modules in SHAPES:
        mods = {k: v for k, v in modules.items()}
        mods["w"] = mods["w"] + ANCHOR
        sc, sources = fixture_scan(mods)
        scoped = ["w.py::zz_move | tickets | - | -"]
        if not check(sc, sources, GOVERNED_FX, KNOWN_FX, [], [], frozenset(), None, scoped):
            out.append(f"{label}: the inventory says nothing")
    return out


def trigger_bites() -> list[str]:
    """A comment inside a trigger body does not hide its target: the closure still holds the governed table."""
    import sqlite3

    import check_write_sites as cws

    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE tickets(id, status); CREATE TABLE zz(a);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE /* hidden */ tickets SET status = 'x'; END;"
    )
    if cws.trigger_closure(c, frozenset({"tickets"})) != {"zz": {"tickets"}}:
        return ["a comment in a trigger body hides the governed table it writes"]
    q = sqlite3.connect(":memory:")
    q.executescript(
        "CREATE TABLE tickets(id, status); CREATE TABLE zz(a);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE 'tickets' SET status = 'x'; END;"
    )
    if cws.trigger_closure(q, frozenset({"tickets"})) != {"zz": {"tickets"}}:
        return ["a single-quoted trigger target hides the governed table it writes"]
    off, seen = (f"tx.execute('UPDATE zz_known SET {x} = 1')" for x in ("off", "seen"))
    for inside, outside, holds in ((off, seen, True), (seen, off, False)):
        body = f"def f(tx, t):\n    with authorize(tx, (), ()):\n        {inside}\n    {outside}\n"
        problems, _, _ = column_problems(body, OF_OFF, "w.py::f | tickets | - | -")
        if bool(problems) == holds:
            return [f"one write in the scope and one outside it, {outside}: {problems}"]
    for label, body in TWICE.items():
        if not column_problems(body, OF_OFF, u="COL = 'seen'\n", v="COL = 'off'\n")[0]:
            return [f"a name with a second value, {label}: not seen"]
    for when, counts in ((ON_DELETE, True), (ON_UPDATE, False)):
        body = f"def f(tx, t):\n    if t:\n        sql = {_INSERT}\n    else:\n        sql = {_DELETE}\n    tx.execute(sql)\n"
        if bool(column_problems(body, when)[0]) != counts:
            return [f"a trigger {when}, one of two texts: {'not seen' if counts else 'counted'}"]
    for label, text in NO_TABLE.items():
        if not column_problems(f"def f(tx, t):\n    tx.execute({text})\n", OF_OFF)[0]:
            return [f"a write without a readable table, {label}: not seen"]
    return [p for case in (*COLUMN_CASES, *KIND_CASES) for p in run_columns(*case)]


# A trigger that runs only for some columns or some kinds: does this writer count as a writer of the governed table?
OF_OFF = "AFTER UPDATE OF off ON zz_known"
COLUMN_CASES: tuple[tuple[str, str, str, bool], ...] = (
    ("sets the column", "'UPDATE zz_known SET off = 1'", OF_OFF, True),
    ("sets it beside another", "'UPDATE zz_known SET a = 1, \"off\" = 2 WHERE a = 0'", OF_OFF, True),
    ("sets it in a row of columns", "'UPDATE zz_known SET (a, off) = (1, 2)'", OF_OFF, True),
    ("sets another column", "'UPDATE zz_known SET seen = 1 WHERE off = 0'", OF_OFF, False),
    ("a column chosen while it runs", "f'UPDATE zz_known SET {t} = 1'", OF_OFF, True),
    ("a quoted column chosen while it runs", "f'UPDATE zz_known SET \"{t}\" = 1'", OF_OFF, True),
    ("a value chosen while it runs, in the WHERE", "f'UPDATE zz_known SET a = 1 WHERE b IN ({t})'", OF_OFF, False),
    ("an insert", "'INSERT INTO zz_known (off) VALUES (1)'", OF_OFF, False),
    (
        "DO UPDATE sets it",
        "'INSERT INTO zz_known (a) VALUES (1) ON CONFLICT (a) DO UPDATE SET off = 1'",
        OF_OFF,
        True,
    ),
    (
        "DO UPDATE sets another column",
        "'INSERT INTO zz_known (a) VALUES (1) ON CONFLICT (a) DO UPDATE SET b = 1'",
        OF_OFF,
        False,
    ),
    ("the end of an insert chosen while it runs", "f'INSERT INTO zz_known (a) VALUES (1) {t}'", OF_OFF, True),
    ("another trigger sets it", "'INSERT INTO zz_first VALUES (1)'", OF_OFF, True),
    ("another trigger sets another column", "'INSERT INTO zz_second VALUES (1)'", OF_OFF, False),
    ("a trigger without columns", "'UPDATE zz_known SET seen = 1'", "AFTER UPDATE ON zz_known", True),
    (
        "a trigger whose column cannot be read",
        "'UPDATE zz_known SET seen = 1'",
        'AFTER UPDATE OF "o f" ON zz_known',
        True,
    ),
)


# A trigger or a foreign-key action runs only for its own kind of write. `zz_first`, `zz_second` and `zz_third`
# lead to `zz_known` by an INSERT, by a DELETE and by a foreign key that sets a column to NULL.
ON_INSERT, ON_UPDATE, ON_DELETE = (f"AFTER {kind} ON zz_known" for kind in ("INSERT", "UPDATE", "DELETE"))
_INSERT, _UPDATE = "'INSERT INTO zz_known (a) VALUES (1)'", "'UPDATE zz_known SET a = 1'"
_DELETE, _UPSERT = "'DELETE FROM zz_known'", _INSERT[:-1] + " ON CONFLICT (a) DO UPDATE SET b = 1'"
_REPLACE, _OR_REPLACE = "'REPLACE INTO zz_known (a) VALUES (1)'", "'INSERT OR REPLACE INTO zz_known (a) VALUES (1)'"
KIND_CASES: tuple[tuple[str, str, str, bool], ...] = (
    ("an insert", _INSERT, ON_INSERT, True),
    ("an insert", _INSERT, ON_UPDATE, False),
    ("an insert", _INSERT, ON_DELETE, False),
    ("an update", _UPDATE, ON_INSERT, False),
    ("an update", _UPDATE, ON_UPDATE, True),
    ("an update", _UPDATE, ON_DELETE, False),
    ("a delete", _DELETE, ON_INSERT, False),
    ("a delete", _DELETE, ON_UPDATE, False),
    ("a delete", _DELETE, ON_DELETE, True),
    ("an upsert", _UPSERT, ON_INSERT, True),
    ("an upsert", _UPSERT, ON_UPDATE, True),
    ("an upsert", _UPSERT, ON_DELETE, False),
    *(("a replace", x, on, True) for x in (_REPLACE, _OR_REPLACE) for on in (ON_INSERT, ON_UPDATE, ON_DELETE)),
    ("a replace counts for every column", _REPLACE, OF_OFF, True),
    ("an update that replaces", "'UPDATE OR REPLACE zz_known SET a = 1'", ON_DELETE, True),
    ("DO UPDATE as a value", "'INSERT INTO zz_known (a) VALUES (\"DO UPDATE\")'", ON_UPDATE, False),
    ("the end of an insert chosen while it runs", "f'INSERT INTO zz_known (a) VALUES (1) {t}'", ON_UPDATE, True),
    ("the values of an insert chosen while it runs", "f'INSERT INTO zz_known (a) VALUES ({t})'", ON_UPDATE, False),
    ("a trigger with a verb in its name", _DELETE, "AFTER INSERT ON zz_known", False),
    ("another trigger deletes", "'DELETE FROM zz_second'", ON_DELETE, True),
    ("another trigger only deletes", "'DELETE FROM zz_second'", ON_UPDATE, False),
    ("another trigger for another kind", "'UPDATE zz_second SET a = 1'", ON_DELETE, False),
    ("a replace goes on in the next trigger", "'REPLACE INTO zz_first (a) VALUES (1)'", ON_DELETE, True),
    ("no replace, so the next trigger deletes nothing", "'INSERT INTO zz_first (a) VALUES (1)'", ON_DELETE, False),
    ("a foreign key sets the column to NULL", "'DELETE FROM zz_third'", OF_OFF, True),
    ("a foreign key sets a column to NULL, which deletes nothing", "'DELETE FROM zz_third'", ON_DELETE, False),
    ("a foreign key for another kind", "'INSERT INTO zz_third (a) VALUES (1)'", OF_OFF, False),
    ("a foreign key alone", "'DELETE FROM zz_fourth'", ON_INSERT, True),
    ("a table that replaces by its own definition", "'INSERT INTO zz_fifth (a) VALUES (1)'", ON_INSERT, True),
)
NO_TABLE = {
    "the word after OR": "f'UPDATE OR {t} zz_known SET a = 1'",
    "the word after OR of an insert": "f'INSERT OR {t} zz_known (a) VALUES (1) ON CONFLICT (a) DO UPDATE SET b = 1'",
    "the dot after the schema": "f'DELETE FROM main {t} zz_known'",
    "the verb after a WITH": "f'WITH c AS (SELECT 1) {t} main.zz_known (a) SELECT 1'",
}


# A name whose second value is the column of the trigger, or can be: its first value says nothing.
SET_COL = "tx.execute(f'UPDATE zz_known SET {COL} = 1')\n"
TWICE = {
    "in an if": "COL = 'seen'\nif len('x'):\n    COL = 'off'\ndef f(tx, t):\n    " + SET_COL,
    "by an import": "COL = 'seen'\nfrom crewhub_loops.v import COL\ndef f(tx, t):\n    " + SET_COL,
    "by a value after its import": "from crewhub_loops.u import COL\nCOL = 'off'\ndef f(tx, t):\n    " + SET_COL,
    "by nonlocal": "def f(tx, t):\n    COL = 'seen'\n    def g():\n        nonlocal COL\n        COL = 'off'\n"
    "    g()\n    " + SET_COL,
    "in the class below it": "class A:\n    COL = 'seen'\n    def f(self, tx):\n        "
    + SET_COL.replace("{COL}", "{self.COL}")
    + "class C(A):\n    COL = 'off'\n",
}


def column_problems(body: str, when: str, *scoped: str, **more: str) -> tuple[list[str], ws.Scanner, dict[str, set[str]]]:
    import sqlite3

    import check_write_sites as cws

    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE zz_first (a); CREATE TABLE zz_second (a); CREATE TABLE zz_third (a UNIQUE);"
        "CREATE TABLE zz_fourth (a UNIQUE); CREATE TABLE zz_fifth (a UNIQUE ON CONFLICT REPLACE);"
        "CREATE TABLE tickets (status REFERENCES zz_fourth(a) ON DELETE CASCADE);"
        'CREATE TABLE zz_known (a UNIQUE, b, seen, off REFERENCES zz_third(a) ON DELETE SET NULL, "o f");'
        f"CREATE TRIGGER t {when} BEGIN UPDATE tickets SET status = 1; END;"
        "CREATE TRIGGER t1 AFTER INSERT ON zz_first BEGIN UPDATE zz_known SET off = 1; END;"
        "CREATE TRIGGER t2 AFTER INSERT ON zz_second BEGIN UPDATE zz_known SET seen = 1; END;"
        'CREATE TRIGGER "after insert on" BEFORE DELETE ON zz_second BEGIN DELETE FROM zz_known; END;'
        "CREATE TRIGGER t4 AFTER DELETE ON zz_fifth BEGIN UPDATE tickets SET status = 1; END;"
    )
    closure = cws.trigger_closure(c, GOVERNED_FX)
    sc, sources = fixture_scan({"w": body + ANCHOR} | more)
    known = KNOWN_FX | {"zz_first", "zz_second", "zz_third", "zz_fourth", "zz_fifth"}
    lines = ["w.py::zz_move | tickets | - | -", *scoped]
    return check(sc, sources, GOVERNED_FX, known, [], [], frozenset(), closure, lines), sc, closure


def run_columns(label: str, text: str, when: str, counts: bool) -> list[str]:
    import check_write_sites as cws

    problems, sc, closure = column_problems(f"def f(tx, t):\n    tx.execute({text})\n", when)
    seen = any("w.py::f | tickets" in p for p in problems)
    if seen != counts or (problems and not seen):
        return [f"a trigger {when}, {label}: {problems or 'not seen'}"]
    if ("w.py::f" in cws.governed_sites(sc, GOVERNED_FX, closure)) != counts:
        return [f"a trigger {when}, {label}: the write sites say something else"]
    return []


def bites() -> list[str]:
    return (
        [p for c in CASES for p in run_case(c)]
        + [p for r in READER_CASES for p in run_reader(r)]
        + trigger_bites()
        + shape_bites()
    )
