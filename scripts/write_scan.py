"""CL-853 B2b: the source scanner behind `check_write_sites.py` (text and AST; nothing runs). It FAILS CLOSED.

It reads every `*.py` of the API package and splits it into UNITS the way Python names a frame: a
function (`f`, `C.m`), a nested function (`outer.<locals>.inner`), a lambda (`outer.<locals>.<lambda>`,
`<lambda>`), a class body (`C`) and the module (`<module>`). That is the id the write journal gives the
function that issued a statement, so a site found here and a function seen there are the same string.

THE RULE. Every database execution call is found: `.execute`, `.executemany`, `.executescript`,
`.query`, `.query_one`, `.query_tuples`, `._sql` (a call by that name on any receiver except an imported
module), its SQL positional or by keyword (`sql=`, `query=`, `statement=`, `text=`). The text of the
statement must be FULLY resolved, or the unit holding the call is UNRESOLVED and fails, unless the unit is
on the pinned list of generic executors. Nothing is skipped silently. What counts as resolved:

- string constants, f-strings, `+`, `%` and `.format` and `.replace` on a constant, local names (an
  assignment, a tuple unpack of constants, an `a if c else b`, `+=` rebuilt in order), module and class
  constants (`SQL`, `self.INS`, `queries.UPDATE`, an imported name), a subscript or `.get` of a module
  dict of constants, the return of a module function;
- a PARAMETER used as a table (`f"UPDATE {table} ..."`) or as the whole text: the literal texts that EVERY
  call of that function gives it. A call is tied to the function through the import map (aliases
  included); a call whose target cannot be identified but has the same bare name rejects the inference.
  Passing the function on by assignment or re-export can hide callers. A re-export leaves findings
  from known callers intact but makes their parameter inference UNRESOLVED.
  A forwarding helper (`def run(tx, sql): tx.execute(sql)`) is the site of the texts its callers give; a
  caller whose text is not readable, or a helper nobody in the package calls, is UNRESOLVED. A method named
  like an execution call (`query`, `execute`...) is a conduit: its callers are execution calls themselves
  and are read there. A lambda that forwards its parameters (`fetch = lambda sql, p: conn.execute(sql, p)`)
  is read through the calls of the callable parameter it is handed to: if ANY call of it gets a text that
  is not a literal, or the lambda goes anywhere else, it is UNRESOLVED.

A statement text is read after SQL comments are removed. It must not START with a placeholder. A write
(`INSERT`, `UPDATE`, `DELETE`, `REPLACE`, also behind `WITH`) needs a table with no placeholder in or next
to its name (`ticket_{kind}` is a placeholder table); a placeholder after a resolved write head, and in a
SELECT, PRAGMA, EXPLAIN or a transaction verb, is fine; DDL with a placeholder is fine only on `temp.`.
A second net reads every upper-case write statement in a string of a unit (not a docstring, not a text
already credited to a forwarder).

The write journal's own road (`domain/write_journal.py`, `db/connection.py` and the plumbing names of
`domain/tx.py`) is not a site: the journal names the CALLER of those. Open, named: the scan covers the API
package only (a plugin's Python and a sibling package are guarded at run time); a generator expression
counts for the function that holds it; a function defined twice under one name (a conditional `def`) is
one unit; what a trigger or a foreign-key action writes is read from the schema (`check_write_sites.Triggers`);
`SQL_RECEIVERS` of the first round is gone: any receiver counts.

A name with more than one value is not read, so its unit is UNRESOLVED.
It reads the text of the code and does not replace a review.
"""

from __future__ import annotations

import ast
import os
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXEC_NAMES = frozenset({"execute", "executemany", "executescript", "_sql"})
QUERY_NAMES = frozenset({"query", "query_one", "query_tuples"})
CALL_NAMES = EXEC_NAMES | QUERY_NAMES
SQL_KEYWORDS = ("sql", "query", "statement", "stmt", "text")
HOLDERS = frozenset({"write_tx", "write", "exclusive"})
TABLE = r"""(?:["'`\[]?(\w+)["'`\]]?\.)?["'`\[]?(\{\}|\w+)["'`\]]?"""
WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+"
    + TABLE,
    re.I,
)
UPPER_SQL = re.compile(
    r"\b(?:INSERT (?:OR \w+ )?INTO|REPLACE INTO|UPDATE|DELETE FROM) "
    + TABLE
    + r"(?=\s*(?:\(|SET\b|VALUES\b|SELECT\b|WHERE\b|DEFAULT\b|RETURNING\b|;|$))",
    re.I,
)
# words an `UPDATE ` / `DELETE FROM ` can be followed by that are not a table
NOT_TABLES = frozenset({"set", "or", "where", "select", "values", "only", "from", "the", "of"})
WRITE_VERBS = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE"})
READ_VERBS = frozenset({"SELECT", "PRAGMA", "EXPLAIN", "VALUES", "WITH"})
TX_VERBS = frozenset({"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE"})
DDL_VERBS = frozenset({"CREATE", "DROP", "ALTER"})
OTHER_VERBS = frozenset({"ATTACH", "DETACH", "VACUUM", "REINDEX", "ANALYZE"})
# Modules whose conduit methods are called from code this scan does not read (a plugin's own).
EXTERNAL_CALLERS = ("plugins/",)
MAX_TEXTS = 64
# The ONLY two places an execution method may be named without being called (a test pins that there are
# exactly two): `AgentKeys.identity_frozen` hands `self.db.query_one` to `frozen_actor`, which runs only its
# two literal SELECT texts (pinned); `Tx._sql` picks `executemany` or `execute` and calls the pick (the
# transaction plumbing: the statement it runs is the caller's, read at the caller).
NAMED_REFERENCES = frozenset(
    {
        ("auth/agents.py::AgentKeys.identity_frozen", "query_one"),
        ("domain/tx.py::Tx._sql", "executemany"),
        ("domain/tx.py::Tx._sql", "execute"),
    }
)
# The ONE place a write text may be built and not run in the function that builds it (a test pins that
# there is exactly one): the body of a generated TEMP trigger of the journal, returned to its installer,
# which `_temp_only` checks before it runs.
NAMED_TEXTS = frozenset({"domain/write_journal.py::_trigger_sql.<locals>.row"})
RUNNER = "_run"  # the journal's own statement runner: an execution call whose text is its SECOND argument
RUNNER_UNIT = "domain/write_journal.py::_run"
MUTATORS = frozenset(
    {"append", "extend", "insert", "add", "update", "remove", "pop", "popitem", "clear", "setdefault", "sort", "reverse", "discard", "__setitem__"}
)
def strip_comments(text: str) -> str:
    """SQL comments out of a text, quote-aware: a `--` or `/*` inside a string literal is not a comment."""
    out: list[str] = []
    i = 0
    quote = ""
    while i < len(text):
        c = text[i]
        if quote:
            out.append(c)
            if c == quote:
                quote = ""
            i += 1
        elif c in "'\"`":
            quote = c
            out.append(c)
            i += 1
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


# A second reading can add findings, never erase one. SQLite allows comments and
# whitespace around a schema dot, and all four quoting styles for a table name.
_SQL_TOKEN = re.compile(
    r"""--[^\n]*|/\*.*?(?:\*/|\Z)|'(?:''|[^'])*'|"(?:""|[^"])*"|"""
    r"""\x60(?:\x60\x60|[^\x60])*\x60|\[[^\]]*\]|\{\}|[\w$]+|\S""",
    re.DOTALL,
)


def trigger_readings(text: str) -> tuple[str, str]:
    """Keep both target checks, but don't count a quoted verb like 'update' as a statement.

    Quote boundaries are still known here. The second reading normalises single quotes
    to double quotes. Keep a readable word in case SQLite uses it as a table name.
    Trigger reachability reads the original names through write_targets. Preserve
    the first reading's existing refusals for longer strings such as 'x update'.
    """

    def mask(match: re.Match[str]) -> str:
        token = match[0]
        if token.startswith("'") and token[1:-1].upper() in WRITE_VERBS:
            return "'value'"
        return token

    masked = _SQL_TOKEN.sub(mask, text)
    return strip_comments(masked), sqlite_words(masked)


def sqlite_words(text: str) -> str:
    """Keep identifier-shaped quoted tokens. Nothing inside a literal is a verb or comment."""
    words = []
    for token in _SQL_TOKEN.findall(text):
        if token.startswith(("--", "/*")):
            continue
        if token[0] in "'\"[\x60":
            name = token[1:-1]
            token = f'"{name}"' if re.fullmatch(r"\w+", name) else "?"
        words.append(token)
    return " ".join(words).replace(" . ", ".")


def _targets(pattern: re.Pattern[str], text: str) -> set[tuple[str, str]]:
    return {((m[1] or "").lower(), m[2].lower()) for m in pattern.finditer(text)}


def write_targets(text: str) -> set[tuple[str, str]]:
    """Migration pins and trigger reachability include every original target."""
    return _targets(WRITE_SQL, strip_comments(text)) | _targets(WRITE_SQL, sqlite_words(text))


def _plain(text: str) -> str:
    """The text without comments. A literal and a name that is no word become `?` or, when they can hold a
    placeholder, `{}`."""

    def word(match: re.Match[str]) -> str:
        token = match[0]
        if token.startswith(("--", "/*")):
            return " "
        if token[0] not in "'\"[\x60":
            return token
        name = token[1:-1]
        if re.fullmatch(r"\w+", name) and name.upper() not in ("SET", "WHERE"):
            return f'"{name}"'
        return "?" if token[0] == "'" and "{}" not in name else "{}"

    return re.sub(r"\s*\.\s*", ".", _SQL_TOKEN.sub(word, text))


KINDS = frozenset({"INSERT", "UPDATE", "DELETE"})
# Beside the three kinds: the write may delete the rows in its way, and so do the writes of its triggers
# (the conflict rule of the outer statement holds in them too).
REPLACES = "REPLACE"


def write_kinds(text: str, table: str) -> frozenset[str] | None:
    """What the writes of `table` in this text do: INSERT, UPDATE, DELETE. An upsert is an INSERT and an
    UPDATE; a REPLACE, also as INSERT OR REPLACE, is all three. None: it cannot be read, so all of them."""
    plain = _plain(text)
    found: set[str] = set()
    for m in WRITE_SQL.finditer(plain):
        if m[2].lower() != table:
            continue
        words = m[0].upper().split()
        verb = words[0]
        if verb == "REPLACE" or words[1:3] == ["OR", "REPLACE"]:
            found |= {"DELETE", REPLACES} if verb == "UPDATE" else {*KINDS, REPLACES}
        found |= {verb} & KINDS
        if verb != "INSERT":
            continue
        depth, before = 0, ""
        for token in re.findall(r"\{\}|\w+|\S", plain[m.end() :]):
            depth += (token == "(") - (token == ")")
            if token == ";" or depth < 0:
                break
            if token == "{}" and depth == 0:
                return None  # it can hold the DO UPDATE
            if before == "DO" and token.upper() == "UPDATE":
                found.add("UPDATE")
            before = token.upper()
        if depth and "{}" in plain:
            return None  # a placeholder holds a parenthesis, and what stands beside it
    return frozenset(found) or None


def set_columns(text: str, table: str) -> frozenset[str] | None:
    """The columns that the writes of `table` in this text set with an UPDATE or a DO UPDATE. None: it
    cannot be read. A name on the right of a `=` counts too: rather one column too many."""
    plain = _plain(text)
    found: set[str] = set()
    seen = False
    for m in WRITE_SQL.finditer(plain):
        if m[2].lower() != table:
            continue
        seen = True
        verb = m[0].split()[0].upper()
        depth, inside, sets = 0, False, False
        for token in re.findall(r"\{\}|\w+|\S", plain[m.end() :]) if verb != "DELETE" else ():
            depth += (token == "(") - (token == ")")
            if token == ";" or depth < 0:
                break
            if token == "{}" and (inside or (depth == 0 and (verb != "UPDATE" or not sets))):
                return None
            if depth == 0 and token.upper() in ("SET", "WHERE"):
                inside = token.upper() == "SET"
                sets = sets or inside
            elif inside and re.match(r"\w", token):
                found.add(token.lower())
        if depth and "{}" in plain:
            return None
        if verb == "UPDATE" and not sets:
            return None
    return frozenset(found) if seen else None


def through(closure: dict[str, set[str]], unit: Fn, table: str, call: ast.AST | None = None) -> set[str]:
    """The governed tables that this unit's writes of `table` (or this one call) reach by triggers and
    foreign-key actions."""
    fired = getattr(closure, "fired", None)
    return fired(table, unit.sets(table, call), unit.does(table, call)) if fired else closure.get(table, set())


def _literal_writes(text: str) -> Iterator[tuple[str, str]]:
    """Keep even repeated original reports, then add newly recognized targets."""
    seen = set()
    for m in UPPER_SQL.finditer(text):
        target = ((m[1] or "").lower(), m[2].lower())
        seen.add(target)
        yield target
    yield from sorted(_targets(UPPER_SQL, sqlite_words(text)) - seen)


OWN_STOP = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
Entry = tuple[str, ast.AST, bool]


@dataclass
class Fn:
    """One unit: what Python would call a frame."""

    module: str
    name: str  # the qualified name the journal reports (`C.m`, `f.<locals>.g`, `<lambda>`, `<module>`)
    nodes: list[ast.AST] = field(default_factory=list)  # more than one when the name is defined twice
    cls: str = ""  # qualified name of the class this unit is a method of
    parent: Fn | None = None
    writes: set[str] = field(default_factory=set)  # tables (a `temp.` table is not one)
    write_calls: list[tuple[ast.AST, str]] = field(default_factory=list)  # (call, table) of each write
    columns: list[tuple[ast.AST | None, str, frozenset[str] | None]] = field(default_factory=list)  # call, table, `set_columns`
    kinds: list[tuple[ast.AST | None, str, frozenset[str] | None]] = field(default_factory=list)  # call, table, `write_kinds`
    main_writes: set[str] = field(default_factory=set)  # tables a statement names as `main.<table>`
    unplaced: set[str] = field(default_factory=set)  # tables only the second net saw: no call to place them
    problems: list[str] = field(default_factory=list)  # why it is UNRESOLVED
    executions: int = 0  # execution calls in its body: a generic entry pins the number
    received: set[str] = field(default_factory=set)  # texts a forwarding helper or lambda is given
    forwards: list[tuple[ast.Call, str]] = field(default_factory=list)  # (call, parameter)
    builds_tx: bool = False  # calls `Tx(...)`: a transaction made from a bare connection
    holds: bool = False  # opens a transaction or a connection write itself
    calls: set[str] = field(default_factory=set)  # bare names of everything it calls
    takes_tx: bool = False
    # Keep resolved schema changes separate from row writes. The frozen-table check
    # also needs to see DDL such as a DROP, rename or temporary trigger.
    ddl: set[str] = field(default_factory=set)

    def sets(self, table: str, call: ast.AST | None = None) -> frozenset[str] | None:
        """The columns its writes of this table (or this one call) set; None: one cannot be read."""
        found = [c for at, t, c in self.columns if t == table and call in (None, at)]
        return None if not found or None in found else frozenset().union(*(c for c in found if c))

    def does(self, table: str, call: ast.AST | None = None) -> frozenset[str] | None:
        """The kinds of its writes of this table (or of this one call); None: one cannot be read."""
        found = [k for at, t, k in self.kinds if t == table and call in (None, at)]
        return None if not found or None in found else frozenset().union(*(k for k in found if k))

    @property
    def ident(self) -> str:
        return f"{self.module}::{self.name}"

    @property
    def bare(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def unresolved(self) -> int:
        return len(self.problems)


@dataclass
class Rec:
    """One call: who makes it, and what it is tied to (None: it cannot be identified)."""

    unit: Fn
    node: ast.Call
    bare: str
    target: str | None = None


def own(root: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a unit's own frame: a nested function, lambda or class is yielded but not entered."""
    skip: list[ast.AST] = []
    if isinstance(root, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        skip = [root.args, *getattr(root, "decorator_list", [])]  # run where the def runs, not inside it
    stack = [n for n in ast.iter_child_nodes(root) if not any(n is k for k in skip)]
    stack.reverse()
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, OWN_STOP):
            children = list(ast.iter_child_nodes(node))
            children.reverse()
            stack.extend(children)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            # a default or a decorator runs where the def runs, in this frame
            more = [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
            more += list(getattr(node, "decorator_list", []))
            more.reverse()
            stack.extend(more)


def params_of(node: ast.AST) -> list[str]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        a = node.args
        out = [x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]]
        if a.vararg:
            out.append(a.vararg.arg)
        if a.kwarg:
            out.append(a.kwarg.arg)
        return out
    return []


def _module_path(dotted: str, here: str) -> str:
    """`crewhub_loops.domain.x` -> `domain/x`; a relative import is read against `here` (no suffix)."""
    if dotted.startswith("."):
        level = len(dotted) - len(dotted.lstrip("."))
        base = here.split("/")[:-1]
        base = base[: len(base) - (level - 1)] if level > 1 else base
        rest = dotted.lstrip(".")
        parts = base + ([p for p in rest.split(".") if p] if rest else [])
        return "/".join(parts)
    parts = dotted.split(".")
    return "/".join(parts[1:]) if parts[0] == "crewhub_loops" else ""


def _name_of(func: ast.AST) -> str:
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _names_bound(node: ast.AST) -> list[str]:
    """Every name this node gives a value: `=`, `+=`, a loop, a `with`, a `case`, `global`, `nonlocal`, an
    import, a `def`, a class."""
    if isinstance(node, ast.Import | ast.ImportFrom):
        return [a.asname or a.name.partition(".")[0] for a in node.names]
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
        return [node.id]
    if isinstance(node, ast.Global | ast.Nonlocal):
        return node.names
    name = getattr(node, "rest", None) if isinstance(node, ast.MatchMapping) else getattr(node, "name", None)
    return [name] if isinstance(node, ast.MatchAs | ast.MatchStar | ast.MatchMapping | ast.ExceptHandler) and name else []


def _constants(body: list[ast.stmt]) -> dict[str, ast.AST]:
    out: dict[str, ast.AST] = {}
    for stmt in body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            if isinstance(stmt.targets[0], ast.Name):
                out[stmt.targets[0].id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            out[stmt.target.id] = stmt.value
    # A name that gets a value twice has no one text: it is not read, so its unit is UNRESOLVED.
    frame = ast.Module(body, [])
    times = Counter(name for node in own(frame) for name in _names_bound(node))
    changed = {name for node in ast.walk(frame) if isinstance(node, ast.Global) for name in node.names}
    return {k: v for k, v in out.items() if times[k] == 1 and k not in changed}


class Scanner:
    def __init__(self) -> None:
        self.trees: dict[str, ast.AST] = {}
        self.ambiguous: dict[str, set[str]] = {}
        self.funcs: dict[str, Fn] = {}
        self.consts: dict[str, dict[str, ast.AST]] = {}
        self.class_consts: dict[tuple[str, str], dict[str, ast.AST]] = {}
        self.imports: dict[str, dict[str, tuple[str, str | None]]] = {}
        self.local_imports: dict[str, dict[int, dict[str, tuple[str, str | None]]]] = {}
        self.recs: list[Rec] = []
        self.by_target: dict[str, list[Rec]] = defaultdict(list)
        self.unknown_by_bare: dict[str, list[Rec]] = defaultdict(list)
        self.unknown_by_kind: dict[tuple[str, str], list[Rec]] = defaultdict(list)
        self.name_uses: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
        self.rec_of: dict[int, Rec] = {}
        self.parent_of: dict[int, ast.AST] = {}
        self.consumed: set[int] = set()
        self._modules: set[str] = set()
        self._local_cache: dict[int, dict[str, list[Entry]]] = {}
        self._inferred: set[str] = set()
        self._imported_names: set[tuple[str, str]] = set()
        self._exports: dict[tuple[str, str], set[str]] = defaultdict(set)

    # -- reading the package -----------------------------------------------------------------

    def add_module(self, module: str, source: str) -> None:
        tree = ast.parse(source)
        path = module.removesuffix(".py")
        self._modules.add(path)
        parent, _, name = path.rpartition("/")
        export_path = parent if name == "__init__" else path
        self.consts[module] = _constants(tree.body)
        self.trees[module] = tree
        imports: dict[str, tuple[str, str | None]] = {}
        ambiguous: set[str] = set()

        def bind_into(
            table: dict[str, tuple[str, str | None]], dup: set[str], name: str, binding: tuple[str, str | None]
        ) -> None:
            if name in table and table[name] != binding:
                dup.add(name)  # one name, two imports of different things
            table[name] = binding

        def read(node: ast.AST, table: dict[str, tuple[str, str | None]], dup: set[str]) -> None:
            if isinstance(node, ast.ImportFrom):
                base = (
                    _module_path("." * node.level + (node.module or ""), module)
                    if node.level or (node.module or "").startswith("crewhub_loops")
                    else None
                )
                for a in node.names:
                    bind_into(table, dup, a.asname or a.name, (base, a.name) if base is not None else ("?", a.name))
                    if base is not None:
                        self._imported_names.add((base, a.name))
                        if table is imports:
                            self._exports[(export_path, a.asname or a.name)].add(f"{base}.py::{a.name}")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    name = a.asname or a.name.split(".")[0]
                    if a.name.startswith("crewhub_loops") and a.asname:
                        bind_into(table, dup, name, (_module_path(a.name, module), None))
                    else:
                        bind_into(table, dup, name, ("?", a.name))

        for node in own(tree):  # the module's own frame: a function's import binds in that function only
            read(node, imports, ambiguous)
        # An imported name that also gets a value here, or by `global`, is not followed to its import.
        given = [n for n in own(tree) if not isinstance(n, ast.Import | ast.ImportFrom)]
        given += [n for n in ast.walk(tree) if isinstance(n, ast.Global)]
        ambiguous |= {name for node in given for name in _names_bound(node)} & imports.keys()
        local: dict[int, dict[str, tuple[str, str | None]]] = {}
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                table: dict[str, tuple[str, str | None]] = {}
                twice: set[str] = set()
                for node in own(fn):
                    read(node, table, twice)
                for name in twice:  # one name, two imports in one function: followed to neither
                    table[name] = ("?", name)
                if table:
                    local[id(fn)] = table
        self.imports[module] = imports
        self.ambiguous[module] = ambiguous
        self.local_imports[module] = local
        root = self._register(Fn(module, "<module>", [tree]))
        self._visit(root, tree, "")

    def _register(self, unit: Fn) -> Fn:
        have = self.funcs.get(unit.ident)
        if have is not None:  # defined twice (a conditional def, several lambdas): one unit
            have.nodes.extend(unit.nodes)
            return have
        self.funcs[unit.ident] = unit
        return unit

    def _note(self, unit: Fn, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.parent_of[id(child)] = node
        if isinstance(node, ast.Call):
            rec = Rec(unit, node, _name_of(node.func))
            self.recs.append(rec)
            self.rec_of[id(node)] = rec

    def _visit(self, unit: Fn, root: ast.AST, prefix: str) -> None:
        """Register the units found in `root`'s own frame and record its calls."""
        for child in ast.iter_child_nodes(root):
            self.parent_of[id(child)] = root
        in_function = unit.name != "<module>"
        for node in own(root):
            self._note(unit, node)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                if isinstance(node, ast.Lambda):
                    qual = f"{unit.name}.<locals>.<lambda>" if in_function else f"{prefix}<lambda>"
                else:
                    qual = f"{unit.name}.<locals>.{node.name}" if in_function else node.name
                child = self._register(
                    Fn(unit.module, qual, [node], unit.cls, unit if in_function else None)
                )
                self._visit(child, node, "")
            elif isinstance(node, ast.ClassDef):
                qual = f"{unit.name}.<locals>.{node.name}" if in_function else node.name
                self._class(unit.module, qual, node)

    def _class(self, module: str, qual: str, node: ast.ClassDef) -> None:
        """A class body: its methods are units named `Class.method`, its own statements are `Class`."""
        body = self._register(Fn(module, qual, [node], qual))
        self.class_consts[(module, qual)] = _constants(node.body)
        for child in ast.iter_child_nodes(node):
            self.parent_of[id(child)] = node
        for stmt in own(node):
            self._note(body, stmt)
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                name = "<lambda>" if isinstance(stmt, ast.Lambda) else stmt.name
                child = self._register(Fn(module, f"{qual}.{name}", [stmt], qual))
                self._visit(child, stmt, "")
            elif isinstance(stmt, ast.ClassDef):
                self._class(module, f"{qual}.{stmt.name}", stmt)

    # -- tying calls to functions ---------------------------------------------------------------

    def _shadowed(self, unit: Fn | None, name: str) -> bool:
        """`name` is a parameter or a local of `unit` or of a function around it."""
        while unit is not None:
            if name in self._params(unit) or name in self._locals(unit):
                return True
            unit = unit.parent
        return False

    def _imported(
        self, module: str, name: str, unit: Fn | None = None
    ) -> tuple[str, str | None] | None:
        """What an import bound `name` to in `module`. None when the name is bound by two different
        imports of the module (a function-level import of another thing) or is shadowed by a parameter or
        a local of the unit asking: then it is not followed (the caller fails closed)."""
        local = self._local_import(module, name, unit)
        if local is not None:
            return None if local[0] == "?" else local
        if name in self.ambiguous.get(module, ()) or self._shadowed(unit, name):
            return None
        found = self.imports.get(module, {}).get(name)
        return None if found is None or found[0] == "?" else found

    def _local_import(
        self, module: str, name: str, unit: Fn | None
    ) -> tuple[str, str | None] | None:
        """What a function-level import of `name` in `unit` or a function around it bound it to."""
        table = self.local_imports.get(module, {})
        while unit is not None:
            for node in unit.nodes:
                found = table.get(id(node), {}).get(name)
                if found is not None:
                    return found
            unit = unit.parent
        return None

    def _module_alias(self, module: str, name: str, unit: Fn | None = None) -> str | None:
        """The module (a path without `.py`) that `name` stands for in `module`, or None."""
        found = self._imported(module, name, unit)
        if found is None:
            return None
        base, orig = found
        if orig is None:
            return base if base in self._modules else None
        sub = f"{base}/{orig}" if base else orig
        return sub if sub in self._modules else None

    def _resolve(self, rec: Rec) -> str | None:
        f = rec.node.func
        unit = rec.unit
        module = unit.module
        if isinstance(f, ast.Name):
            bound = self._local_import(module, f.id, unit)
            if bound is not None:  # a function-level import: that, not a module-level function of the name
                target = f"{bound[0]}.py::{bound[1]}" if bound[0] != "?" and bound[1] else ""
                return target if target in self.funcs else None
            parent: Fn | None = unit
            while parent is not None:  # a function defined in an enclosing function
                cand = f"{module}::{parent.name}.<locals>.{f.id}"
                if cand in self.funcs:
                    return cand
                parent = parent.parent
            if f"{module}::{f.id}" in self.funcs:
                return f"{module}::{f.id}"
            found = self._imported(module, f.id, unit)
            if found is not None and found[1] is not None:
                target = f"{found[0]}.py::{found[1]}"
                return target if target in self.funcs else None
            return None
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            base = f.value.id
            if base in ("self", "cls") and unit.cls:
                cand = f"{module}::{unit.cls}.{f.attr}"
                return cand if cand in self.funcs else None
            sub = self._module_alias(module, base, unit)
            if sub is not None:
                cand = f"{sub}.py::{f.attr}"
                return cand if cand in self.funcs else None
            if f"{module}::{base}.{f.attr}" in self.funcs:  # `Class.method(...)` in the same module
                return f"{module}::{base}.{f.attr}"
            found = self._imported(module, base, unit)
            if found is not None and found[1] is not None:
                cand = f"{found[0]}.py::{found[1]}.{f.attr}"
                return cand if cand in self.funcs else None
        return None

    # -- the text of an expression -------------------------------------------------------------

    def _locals(self, unit: Fn) -> dict[str, list[Entry]]:
        """name -> [(kind, value, mandatory)]: `set`, `aug` or `opaque`, in source order."""
        key = id(unit)
        if key in self._local_cache:
            return self._local_cache[key]
        out: dict[str, list[Entry]] = defaultdict(list)
        opaque = ast.Call(func=ast.Name("?"), args=[], keywords=[])

        def names_of(target: ast.AST) -> Iterator[str]:
            for t in ast.walk(target):
                if isinstance(t, ast.Name):
                    yield t.id

        for root in unit.nodes:
            body = getattr(root, "body", [])
            direct = {id(s) for s in body if isinstance(s, ast.stmt)} if isinstance(body, list) else set()
            for inner in ast.walk(root):  # a function inside it changes the name
                if isinstance(inner, ast.Nonlocal):
                    for n in inner.names:
                        out[n].append(("opaque", opaque, True))
            for node in own(root):
                if isinstance(node, ast.MatchAs | ast.MatchStar | ast.MatchMapping):
                    for n in _names_bound(node):
                        out[n].append(("opaque", opaque, True))
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            out[t.id].append(("set", node.value, True))
                        elif isinstance(t, ast.Tuple | ast.List):
                            branches = (
                                [node.value.body, node.value.orelse]
                                if isinstance(node.value, ast.IfExp)
                                else [node.value]
                            )
                            for i, el in enumerate(t.elts):
                                if isinstance(el, ast.Name):
                                    for br in branches:
                                        if isinstance(br, ast.Tuple) and len(br.elts) == len(t.elts):
                                            out[el.id].append(("set", br.elts[i], True))
                                        else:
                                            out[el.id].append(("opaque", opaque, True))
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    if node.value is not None:
                        out[node.target.id].append(("set", node.value, True))
                elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                    kind = "aug" if isinstance(node.op, ast.Add) else "opaque"
                    out[node.target.id].append((kind, node.value, id(node) in direct))
                elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
                    items = self._literal_items(unit, node.iter, out)
                    tgt = node.target
                    if items is not None and isinstance(tgt, ast.Name):
                        out[tgt.id].extend(("set", e, True) for e in items)
                    elif (
                        items is not None
                        and isinstance(tgt, ast.Tuple)
                        and all(isinstance(t, ast.Name) for t in tgt.elts)
                        and all(isinstance(e, ast.Tuple) and len(e.elts) == len(tgt.elts) for e in items)
                    ):
                        for i, t in enumerate(tgt.elts):
                            if isinstance(t, ast.Name):
                                out[t.id].extend(("set", e.elts[i], True) for e in items if isinstance(e, ast.Tuple))
                    else:
                        for n in names_of(node.target):
                            out[n].append(("opaque", opaque, True))
                elif isinstance(node, ast.NamedExpr):
                    for n in names_of(node.target):
                        out[n].append(("opaque", opaque, True))
                elif isinstance(node, ast.With | ast.AsyncWith):
                    for item in node.items:
                        if item.optional_vars is not None:
                            for n in names_of(item.optional_vars):
                                out[n].append(("opaque", opaque, True))
        again = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        for root in unit.nodes:  # a name with a value that an import or a `def` replaces
            for n in (n for node in own(root) if isinstance(node, again) for n in _names_bound(node)):
                if n in out:
                    out[n].append(("opaque", opaque, True))
        self._local_cache[key] = out
        return out

    def _mutated(self, roots: list[ast.AST], name: str, attr: bool = False) -> bool:
        """A collection called `name` is changed somewhere in `roots` (a method that mutates it, an item
        set or deleted, `+=`): it is then no literal."""

        def is_name(n: ast.AST) -> bool:
            if attr:
                return isinstance(n, ast.Attribute) and n.attr == name
            return isinstance(n, ast.Name) and n.id == name

        for root in roots:
            for n in ast.walk(root):
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr in MUTATORS
                    and is_name(n.func.value)
                ):
                    return True
                if isinstance(n, ast.AugAssign) and is_name(n.target):
                    return True
                targets = (
                    n.targets
                    if isinstance(n, ast.Assign | ast.Delete)
                    else [n.target]
                    if isinstance(n, ast.AugAssign | ast.AnnAssign)
                    else []
                )
                if any(isinstance(t, ast.Subscript) and is_name(t.value) for t in targets):
                    return True
        return False

    def _literal_items(
        self, unit: Fn, node: ast.AST, seen: dict[str, list[Entry]]
    ) -> list[ast.AST] | None:
        """The elements of a literal tuple or list: written there, or bound once to one (a local name
        assigned before the loop, or a module constant)."""
        if isinstance(node, ast.Tuple | ast.List):
            return None if any(isinstance(e, ast.Starred) for e in node.elts) else list(node.elts)
        if isinstance(node, ast.Name):
            entries = seen.get(node.id)
            if entries is not None and len(entries) == 1 and entries[0][0] == "set":
                if self._mutated(unit.nodes, node.id):
                    return None
                return self._literal_items(unit, entries[0][1], {})
            if not entries and node.id not in self._params(unit):
                found = self.consts.get(unit.module, {}).get(node.id)
                if found is None or self._mutated([self.trees[unit.module]], node.id):
                    return None
                return self._literal_items(unit, found, {})
        return None

    def _params(self, unit: Fn) -> set[str]:
        out: set[str] = set()
        for n in unit.nodes:
            out |= set(params_of(n))
        return out

    def _text(self, unit: Fn, node: ast.AST, depth: int = 0) -> list[str] | None:
        """The possible texts of an expression; an empty set of texts is no reading (None)."""
        return self._text_inner(unit, node, depth) or None

    def _text_inner(self, unit: Fn, node: ast.AST, depth: int = 0) -> list[str] | None:
        """The possible texts of an expression, None when it cannot be read. A piece that cannot be
        read inside a longer text is `{}`."""
        if depth > 8:
            return None
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else None
        if isinstance(node, ast.JoinedStr):
            out = [""]
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    out = [o + v.value for o in out]
                elif isinstance(v, ast.FormattedValue):
                    inner = self._text(unit, v.value, depth + 1)
                    out = [o + i for o in out for i in (inner if inner is not None else ["{}"])]
                if len(out) > MAX_TEXTS:
                    return None
            return out
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._text(unit, node.left, depth + 1)
            right = self._text(unit, node.right, depth + 1)
            out = [
                (a if left is not None else "{}") + (b if right is not None else "{}")
                for a in (left or [""])
                for b in (right or [""])
            ]
            return out if len(out) <= MAX_TEXTS else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            left = self._text(unit, node.left, depth + 1)
            if left is None:
                return None
            return [re.sub(r"%(?:\([^)]*\))?[-+ #0-9.*]*[a-zA-Z]", "{}", x) for x in left]
        if isinstance(node, ast.IfExp):
            a = self._text(unit, node.body, depth + 1)
            b = self._text(unit, node.orelse, depth + 1)
            return None if a is None or b is None else a + b
        if isinstance(node, ast.Call):
            return self._call_text(unit, node, depth)
        if isinstance(node, ast.Subscript):
            holder = self._holder(unit, node.value)
            if isinstance(holder, ast.Dict):
                return self._union(unit, holder.values, depth)
            if isinstance(holder, ast.Tuple | ast.List):
                return self._union(unit, holder.elts, depth)
            return None
        if isinstance(node, ast.Attribute):
            value = self._attr_const(unit, node)
            return None if value is None else self._text(unit, value, depth + 1)
        if isinstance(node, ast.Name):
            return self._name_text(unit, node, depth)
        return None

    def _name_text(self, unit: Fn, node: ast.Name, depth: int) -> list[str] | None:
        entries = self._locals(unit).get(node.id)
        if not entries:
            if node.id in self._params(unit):  # a parameter is never a module constant of the same name
                return self.param_texts(unit, node.id, depth + 1)
            if self._shadowed(unit.parent, node.id):  # a name of a function around it: not read
                return None
            found = self.consts.get(unit.module, {}).get(node.id)
            if found is not None:
                return self._text(unit, found, depth + 1)
            imp = self._imported(unit.module, node.id, unit)
            if imp is not None and imp[1] is not None:
                other = self.consts.get(f"{imp[0]}.py", {}).get(imp[1])
                home = self.funcs.get(f"{imp[0]}.py::<module>")
                if other is not None and home is not None:
                    return self._text(home, other, depth + 1)
            if node.id in self._params(unit):
                return self.param_texts(unit, node.id, depth + 1)
            return None
        if any(k == "opaque" for k, _, _ in entries) or node.id in self._params(unit):
            return None  # a parameter that is assigned again in the function has no one text
        sets = [v for k, v, _ in entries if k == "set"]
        if not sets:
            return None
        variants: list[str] = []
        for v in sets:
            t = self._text(unit, v, depth + 1)
            if t is None:
                return None
            variants.extend(t)
        for k, v, mandatory in entries:
            if k != "aug":
                continue
            t = self._text(unit, v, depth + 1)
            piece = t if t is not None else ["{}"]
            grown = [a + b for a in variants for b in piece]
            variants = grown if mandatory else variants + grown
            if len(variants) > MAX_TEXTS:
                return None
        return variants

    def _union(self, unit: Fn, nodes: list[Any], depth: int) -> list[str] | None:
        texts: list[str] = []
        for v in nodes:
            if v is None:
                return None
            t = self._text(unit, v, depth + 1)
            if t is None:
                return None
            texts.extend(t)
        return texts

    def _holder(self, unit: Fn, node: ast.AST) -> ast.AST | None:
        """The literal dict, tuple or list a name or attribute stands for (a module or class constant)."""
        if isinstance(node, ast.Name):
            if self._locals(unit).get(node.id) or self._mutated([self.trees[unit.module]], node.id):
                return None
            return self.consts.get(unit.module, {}).get(node.id)
        if isinstance(node, ast.Attribute):
            found = self._attr_const(unit, node)
            if isinstance(found, ast.Dict | ast.List | ast.Tuple | ast.Set) and self._mutated(
                list(self.trees.values()), node.attr, attr=True
            ):
                return None
            return found
        return None

    def _attr_const(self, unit: Fn, node: ast.Attribute) -> ast.AST | None:
        if not isinstance(node.value, ast.Name):
            return None
        base, module = node.value.id, unit.module
        if base in ("self", "cls") and unit.cls:
            if self._instance_assigned(module, unit.cls, node.attr) or self._overridden(unit.cls, node.attr):
                return None
            return self.class_consts.get((module, unit.cls), {}).get(node.attr)
        if (module, base) in self.class_consts:
            if self._instance_assigned(module, base, node.attr):
                return None
            return self.class_consts[(module, base)].get(node.attr)
        sub = self._module_alias(module, base, unit)
        if sub is not None:
            return self.consts.get(f"{sub}.py", {}).get(node.attr)
        return None

    def _overridden(self, cls: str, attr: str) -> bool:
        """A class below this one, however far, gives `attr` its own value: `self.attr` can be that."""
        names, grown = {cls.rsplit(".", 1)[-1]}, True
        classes = [n for t in self.trees.values() for n in ast.walk(t) if isinstance(n, ast.ClassDef)]
        below: list[ast.ClassDef] = []
        while grown:
            more = [c for c in classes if c not in below and any(_name_of(b) in names for b in c.bases)]
            below += more
            names |= {c.name for c in more}
            grown = bool(more)
        return any(attr in _names_bound(n) for c in below for n in own(c))

    def _instance_assigned(self, module: str, cls: str, attr: str) -> bool:
        """The class sets `<anything>.attr` anywhere in its body (an `__init__`, a method): then the class
        value is a default, not a constant, and the text is not read."""
        last = cls.rsplit(".", 1)[-1]
        for node in ast.walk(self.trees[module]):
            if isinstance(node, ast.ClassDef) and node.name == last:
                for n in ast.walk(node):
                    if isinstance(n, ast.Attribute) and n.attr == attr and isinstance(n.ctx, ast.Store | ast.Del):
                        return True
        return False

    def _call_text(self, unit: Fn, node: ast.Call, depth: int) -> list[str] | None:
        f = node.func
        if isinstance(f, ast.Attribute):
            if f.attr == "join":
                return ["{}"]
            if f.attr in ("format", "replace"):
                recv = self._text(unit, f.value, depth + 1)
                if recv is not None and f.attr == "format":
                    return [re.sub(r"\{[^{}]*\}", "{}", x) for x in recv]
                if recv is not None and len(node.args) == 2:
                    old = self._text(unit, node.args[0], depth + 1)
                    new = self._text(unit, node.args[1], depth + 1)
                    if old is None or len(old) != 1:
                        return None
                    return [x.replace(old[0], y) for x in recv for y in (new or ["{}"])]
            if f.attr == "get" and node.args:
                holder = self._holder(unit, f.value)
                if isinstance(holder, ast.Dict):
                    default = node.args[1:2]  # only an explicit default joins the set
                    return self._union(unit, [*holder.values, *default], depth)
        rec = self.rec_of.get(id(node))
        target = self.funcs.get(rec.target) if rec is not None and rec.target else None
        if target is not None and len(target.nodes) == 1:
            returns = [n for n in own(target.nodes[0]) if isinstance(n, ast.Return) and n.value]
            if returns:
                return self._union(target, [r.value for r in returns if r.value], depth)
        return None

    # -- parameters: what every caller gives --------------------------------------------------

    def param_texts(self, fn: Fn, name: str, depth: int = 0) -> list[str] | None:
        """The texts every call of `fn` gives parameter `name`; None when any call cannot be read, a
        call of that name cannot be tied to a function, or nobody calls it."""
        if depth > 6 or len(fn.nodes) != 1:
            return None
        node = fn.nodes[0]
        names = params_of(node)
        if name not in names:
            return None
        drop = 1 if fn.cls and names and names[0] in ("self", "cls") else 0
        visible = names[drop:]
        index = visible.index(name) if name in visible else -1
        recs = self.by_target.get(fn.ident, [])
        if not recs or self._unknown_caller(fn) or self.reference_road(fn) is not None:
            return None
        out: list[str] = []
        for rec in recs:
            call = rec.node
            if any(isinstance(a, ast.Starred) for a in call.args) or any(
                k.arg is None for k in call.keywords
            ):
                return None
            arg = next((k.value for k in call.keywords if k.arg == name), None)
            if arg is None and 0 <= index < len(call.args):
                arg = call.args[index]
            if arg is None:
                arg = self._default(node, name)
                if arg is None:
                    return None
            t = self._text(rec.unit, arg, depth + 1)
            if t is None:
                return None
            for c in ast.walk(arg):
                self.consumed.add(id(c))
            out.extend(t)
            if len(out) > MAX_TEXTS:
                return None
        self._inferred.add(fn.ident)
        return out

    def _unknown_caller(self, fn: Fn) -> bool:
        """A call that might be a call of `fn` but is not tied to it. A method is called through an
        attribute; a function nested in another can only be called by its name inside its module; a
        module function by its name anywhere."""
        if fn.cls:
            return bool(self.unknown_by_kind.get(("attr", fn.bare)))
        local = ".<locals>." in fn.name
        if not local and self.unknown_by_kind.get(("attr", fn.bare)):
            return True  # `pkg.mod.name(...)`, or a call on an object, that is tied to nothing
        return any(
            not local or r.unit.module == fn.module for r in self.unknown_by_kind.get(("name", fn.bare), ())
        )

    @staticmethod
    def _default(node: ast.AST, name: str) -> ast.AST | None:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return None
        a = node.args
        positional = [*a.posonlyargs, *a.args]
        defaults: dict[str, ast.AST] = {}
        if a.defaults:
            defaults.update(zip((x.arg for x in positional[-len(a.defaults) :]), a.defaults))
        for x, d in zip(a.kwonlyargs, a.kw_defaults):
            if d is not None:
                defaults[x.arg] = d
        return defaults.get(name)

    # -- the analysis -------------------------------------------------------------------------

    def analyse(self) -> None:
        for rec in self.recs:
            rec.target = self._resolve(rec)
            if rec.target is not None:
                self.by_target[rec.target].append(rec)
            elif rec.bare:
                self.unknown_by_bare[rec.bare].append(rec)
                kind = "attr" if isinstance(rec.node.func, ast.Attribute) else "name"
                self.unknown_by_kind[(kind, rec.bare)].append(rec)
        self._index_uses()
        for unit in self.funcs.values():
            self._direct(unit)
        for unit in self.funcs.values():
            self._forwarded(unit)
        for unit in self.funcs.values():
            self._second_net(unit)
        self._check_reexports()
        for unit in self.funcs.values():
            lambdas = sum(isinstance(n, ast.Lambda) for n in unit.nodes)
            if lambdas > 1 and unit.writes:
                self._fail(unit, unit.nodes[0], f"{lambdas} lambdas with one name write: one issuer, no telling them apart")

    def _check_reexports(self) -> None:
        """A second import or an untied attribute can reach a function under another name.
        Refuse after classification so the writes from known callers are still reported."""
        for binding, targets in self._exports.items():
            attr = ("attr", binding[1])
            if binding in self._imported_names or self.unknown_by_kind.get(attr) or self.name_uses.get(attr):
                for ident in sorted(targets & self._inferred):
                    fn = self.funcs[ident]
                    self._fail(fn, fn.nodes[0], "a re-export can hide callers of this function")

    def _index_uses(self) -> None:
        """Every use of a name that is not a call of it: ("name", bare) for a bare Name, ("attr", bare) for
        an Attribute: (module, line). A callback, a variable, a table of handlers, `getattr(x, "name")`."""
        for module, tree in self.trees.items():
            inner = {
                id(a)
                for fn in ast.walk(tree)
                if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
                for a in ast.walk(fn)
                if isinstance(a, ast.alias)
            }
            aliases = {
                a.asname: a.name
                for a in ast.walk(tree)
                if isinstance(a, ast.alias) and a.asname
            }
            for node in ast.walk(tree):
                kind, bare = "", ""
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    kind, bare = "name", node.id
                elif isinstance(node, ast.Attribute):
                    kind, bare = "attr", node.attr
                elif (
                    isinstance(node, ast.Call)
                    and _name_of(node.func) == "getattr"
                    and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                ):
                    self.name_uses[("attr", node.args[1].value)].append((module, node.lineno))
                    self.name_uses[("name", node.args[1].value)].append((module, node.lineno))
                    continue
                if isinstance(node, ast.alias):  # `from x import name [as other]`, in a module
                    inside = id(node) in inner
                    kind = "importas" if node.asname else "localimport" if inside else "import"
                    self.name_uses[(kind, node.name)].append((module, getattr(node, "lineno", 0)))
                    if inside and node.asname:
                        self.name_uses[("localimport", node.name)].append((module, getattr(node, "lineno", 0)))
                    continue
                if not bare:
                    continue
                above = self.parent_of.get(id(node))
                if isinstance(above, ast.Call) and above.func is node:
                    continue
                if kind == "name" and isinstance(above, ast.Attribute):
                    continue  # the base of `x.y`: a use of x
                self.name_uses[(kind, bare)].append((module, getattr(node, "lineno", 0)))
                if kind == "name" and bare in aliases:  # the alias handed on as a value is the function handed on
                    self.name_uses[("name", aliases[bare])].append((module, getattr(node, "lineno", 0)))

    def reference_road(self, fn: Fn) -> tuple[str, int] | None:
        """A use of the function's name that is not a call, in the scope where the name means this function:
        a method is named through an attribute; a function made inside another, only inside that one; a module
        function by a name or an attribute anywhere. A decorated function is one too. Collisions of another
        scope (a local variable called `rows`) do not count."""
        if any(
            not (isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod"))
            for n in fn.nodes
            for d in getattr(n, "decorator_list", [])
        ):  # a registration; `staticmethod` and `classmethod` register nothing
            return fn.module, getattr(fn.nodes[0], "lineno", 0)
        if fn.cls:
            return next(iter(self.name_uses.get(("attr", fn.bare), [])), None)
        if ".<locals>." in fn.name:
            holder = fn.parent
            spans = [
                (getattr(n, "lineno", 0), getattr(n, "end_lineno", 0))
                for n in (holder.nodes if holder else [])
            ]
            for module, line in self.name_uses.get(("name", fn.bare), []):
                if module == fn.module and any(a <= line <= b for a, b in spans):
                    return module, line
            return None
        for kind in ("name", "attr"):
            use = next(iter(self.name_uses.get((kind, fn.bare), [])), None)
            if use is not None:
                return use
        return None

    def _direct(self, unit: Fn) -> None:
        for root in unit.nodes:
            for p in params_of(root):
                unit.takes_tx = unit.takes_tx or p == "tx"
            if isinstance(root, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                for a in [*root.args.posonlyargs, *root.args.args, *root.args.kwonlyargs]:
                    ann = a.annotation
                    if (isinstance(ann, ast.Name) and ann.id == "Tx") or (
                        isinstance(ann, ast.Constant) and ann.value == "Tx"
                    ):
                        unit.takes_tx = True
            for node in own(root):
                if self._runner_reference(unit, node):
                    unit.executions += 1
                    self._fail(unit, node, "the journal's statement runner that is not a direct call")
                if isinstance(node, ast.Attribute) and node.attr in CALL_NAMES:
                    above = self.parent_of.get(id(node))
                    held = isinstance(node.value, ast.Name) and (
                        self._module_alias(unit.module, node.value.id, unit) is not None
                    )
                    if (
                        not held
                        and not (isinstance(above, ast.Call) and above.func is node)
                        and not self._url_query(unit, node)
                        and (unit.ident, node.attr) not in NAMED_REFERENCES
                    ):
                        unit.executions += 1
                        self._fail(unit, node, "an execution method that is not a direct call")
                if (
                    isinstance(node, ast.Call)
                    and _name_of(node.func) == "getattr"
                    and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in CALL_NAMES
                ):
                    unit.executions += 1
                    self._fail(unit, node, "an execution method taken by name")
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                name = _name_of(f)
                if name:
                    unit.calls.add(name)
                    unit.holds = unit.holds or name in HOLDERS
                    unit.builds_tx = unit.builds_tx or name == "Tx"
                runner = False
                if name == RUNNER:
                    rec = self.rec_of.get(id(node))
                    runner = rec is not None and rec.target == RUNNER_UNIT
                if name not in CALL_NAMES and not runner:
                    continue
                if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                    if self._module_alias(unit.module, f.value.id, unit) is not None:
                        continue  # a function of an imported module, not a database handle
                unit.executions += 1
                if runner:  # `_run(conn, sql, params)`: the text is the second argument
                    arg = node.args[1] if len(node.args) > 1 else None
                    self._statement(unit, root, node, arg if arg is not None else False, True)
                else:
                    self._statement(unit, root, node)

    def _runner_reference(self, unit: Fn, node: ast.AST) -> bool:
        """`_run` named and not called, and not a function of that name made here (`self._run` of the
        class's own method, a local `def _run`): it could be the journal's runner, or unread."""
        above = self.parent_of.get(id(node))
        if isinstance(above, ast.Call) and above.func is node:
            return False
        if isinstance(node, ast.Attribute) and node.attr == RUNNER:
            own = (
                isinstance(node.value, ast.Name)
                and node.value.id in ("self", "cls")
                and unit.cls
                and f"{unit.module}::{unit.cls}.{RUNNER}" in self.funcs
            )
            return not own
        if isinstance(node, ast.Name) and node.id == RUNNER and isinstance(node.ctx, ast.Load):
            parent: Fn | None = unit
            while parent is not None:
                if f"{unit.module}::{parent.name}.<locals>.{RUNNER}" in self.funcs:
                    return False
                parent = parent.parent
            return f"{unit.module}::{RUNNER}" not in self.funcs or unit.module == RUNNER_UNIT.split("::")[0]
        return False

    def _url_query(self, unit: Fn, node: ast.Attribute) -> bool:
        """`parts.query` where `parts` is bound in this function to `urlsplit(...)`, `urlparse(...)` or `parse_https(...)` (the package's own wrapper that returns a split URL):
        the query string of a URL, not the database method."""
        if node.attr != "query" or not isinstance(node.value, ast.Name):
            return False
        entries = self._locals(unit).get(node.value.id)
        return bool(entries) and all(
            k == "set"
            and isinstance(v, ast.Call)
            and _name_of(v.func) in ("urlsplit", "urlparse", "parse_https")
            for k, v, _ in entries
        )

    @staticmethod
    def _first_arg(call: ast.Call) -> ast.AST | None:
        """The first positional argument: the SQL a callable parameter is called with."""
        return call.args[0] if call.args and not isinstance(call.args[0], ast.Starred) else None

    @staticmethod
    def _sql_arg(call: ast.Call) -> ast.AST | None:
        if call.args and not isinstance(call.args[0], ast.Starred):
            return call.args[0]
        for k in call.keywords:
            if k.arg in SQL_KEYWORDS:
                return k.value
        return None

    def _statement(
        self, unit: Fn, root: ast.AST, call: ast.Call, given: Any = None, runner: bool = False
    ) -> None:
        arg = self._sql_arg(call) if given is None else (given or None)
        if arg is None:
            self._fail(unit, call, "no statement argument it can read")
            return
        if (
            isinstance(arg, ast.Name)
            and arg.id in params_of(root)
            and not self._locals(unit).get(arg.id)
        ):
            unit.forwards.append((call, arg.id))
            return
        texts = self._text(unit, arg)
        if texts is None:
            if not runner:  # the runner's own line (guard `_temp_only`, pinned) refuses what is not temp
                self._fail(unit, call, "its text cannot be read")
            return
        self._classify(unit, call, texts)

    @staticmethod
    def _fail(unit: Fn, call: ast.AST, why: str) -> None:
        unit.problems.append(f"line {getattr(call, 'lineno', 0)}: {why}")

    @staticmethod
    def _statements(text: str) -> list[str]:
        """The statements of a text (an `executescript` holds several), split where SQLite says one ends."""
        out: list[str] = []
        acc = ""
        for piece in re.split(r"(;)", text):
            acc += piece
            if piece == ";" and sqlite3.complete_statement(acc):
                out.append(acc)
                acc = ""
        if acc.strip():
            out.append(acc)
        return [x.strip() for x in out if x.strip().strip(";").strip()]

    def _classify(self, unit: Fn, call: ast.AST, texts: list[str]) -> None:
        for raw in texts:
            for text in self._statements(strip_comments(raw)):
                self._classify_one(unit, call, text)
            extra = _targets(WRITE_SQL, sqlite_words(raw)) - _targets(WRITE_SQL, strip_comments(raw))
            for schema, table in sorted(extra):
                if table == "{}":
                    self._fail(unit, call, "the table of a write is a placeholder")
                elif table not in NOT_TABLES and schema != "temp":
                    unit.writes.add(table)
                    unit.write_calls.append((call, table))
                    unit.columns.append((call, table, set_columns(raw, table)))
                    unit.kinds.append((call, table, write_kinds(raw, table)))
                    if schema == "main":
                        unit.main_writes.add(table)

    def _classify_one(self, unit: Fn, call: ast.AST, text: str) -> None:
        head = re.match(r"(\w+)", text)
        verb = head.group(1).upper() if head else ""
        if text.startswith("{}") or not verb:
            self._fail(unit, call, "its text starts with something that cannot be read")
            return
        matches = list(WRITE_SQL.finditer(text))
        if verb == "WITH":
            outer = text
            while True:  # the CTE bodies go; what stays holds the terminal verb
                inner = re.sub(r"\([^()]*\)", " ", outer)
                if inner == outer:
                    break
                outer = inner
            last = re.search(r"\b(?:SELECT|INSERT|UPDATE|DELETE|REPLACE|VALUES)\b", outer, re.I)
            # a placeholder that can hold the verb: before the final statement, or across a parenthesis
            if not last or "{}" in outer[: last.start()] or ("{}" in outer and re.search(r"[()]", outer)):
                self._fail(unit, call, "a WITH whose final statement cannot be read")
                return
            if not matches and re.search(r"\b(?:INSERT|REPLACE|UPDATE|DELETE)\b", outer, re.I):
                self._fail(unit, call, "a WITH whose write cannot be read")
                return
        if verb in WRITE_VERBS or (verb == "WITH" and matches):
            # The verb of the statement itself needs a table: not one from a value or from a DO UPDATE, and
            # not the word after a placeholder (`UPDATE OR {} t`, `DELETE FROM main {} t`).
            own_write = WRITE_SQL.match(text if verb != "WITH" else outer[last.start() :])
            if (own_write is None and (verb != "WITH" or last[0].upper() in WRITE_VERBS)) or (
                own_write and own_write.group(2).lower() in NOT_TABLES | {"main", "temp"}
            ):
                self._fail(unit, call, "a write whose table cannot be read")
            for m in matches:
                schema, table = (m.group(1) or "").lower(), m.group(2).lower()
                if table == "{}" or text[m.end() : m.end() + 2] == "{}":
                    self._fail(unit, call, "the table of a write is a placeholder")
                elif table in NOT_TABLES or schema == "temp":
                    continue
                else:
                    unit.writes.add(table)
                    unit.write_calls.append((call, table))
                    unit.columns.append((call, table, set_columns(text, table)))
                    unit.kinds.append((call, table, write_kinds(text, table)))
                    if schema == "main":
                        unit.main_writes.add(table)
        elif verb in READ_VERBS or verb in TX_VERBS or verb in OTHER_VERBS:
            return
        elif verb in DDL_VERBS:
            unit.ddl.add(text)
            temp_target = re.match(
                r"CREATE\s+TEMP(?:ORARY)?\s|DROP\s+\w+\s+(?:IF\s+EXISTS\s+)?temp\.", text, re.I
            )
            if "{}" in text and not temp_target:
                self._fail(unit, call, "DDL with a placeholder whose target is not temp")
        else:
            self._fail(unit, call, f"a statement that starts with {verb!r}")

    def _forwarded(self, unit: Fn) -> None:
        if not unit.forwards:
            return
        call = unit.forwards[0][0]
        if any(isinstance(n, ast.Lambda) for n in unit.nodes):
            texts = self._lambda_texts(unit)
            if texts is None:
                self._fail(unit, call, "a lambda that forwards its text goes where it cannot be read")
                return
        elif unit.cls and unit.bare in CALL_NAMES:
            if unit.module.startswith(EXTERNAL_CALLERS) and not self.by_target.get(unit.ident):  # no caller it can tie: only a pinned guard covers it
                self._fail(unit, call, "a method that forwards its text and no caller in the package is tied to it")
            return  # a conduit: its callers are execution calls and are read where they stand
        else:
            texts = []
            for _call, param in unit.forwards:
                t = self.param_texts(unit, param)
                if t is None:
                    self._fail(unit, call, f"a caller's text for {param!r} cannot be read")
                    return
                texts.extend(t)
        unit.received |= set(texts)
        self._classify(unit, call, texts)

    def _lambda_texts(self, unit: Fn) -> list[str] | None:
        """The texts a forwarding lambda is given (the unit may hold several lambdas of one name): the
        calls of the callable parameter it is handed to, or of the local name it is bound to. None when
        any of them goes anywhere else."""
        if unit.parent is None:
            return None
        firsts = {params_of(n)[0] for n in unit.nodes if params_of(n)}
        if not {p for _c, p in unit.forwards} <= firsts:
            return None  # the statement is not the lambda's first parameter: the callers' first argument is not it
        out: list[str] = []
        for node in unit.nodes:
            t = self._one_lambda(unit.parent, node)
            if t is None:
                return None
            out.extend(t)
        return out or None

    def _one_lambda(self, holder: Fn, node: ast.AST) -> list[str] | None:
        up = self.parent_of.get(id(node))
        if isinstance(up, ast.Call):
            slot = self._slot(up, node)
            return self._callable_texts(*slot) if slot else None
        names: list[str] = []
        if isinstance(up, ast.Assign):
            names = [t.id for t in up.targets if isinstance(t, ast.Name)]
        elif isinstance(up, ast.AnnAssign) and isinstance(up.target, ast.Name):
            names = [up.target.id]
        if len(names) != 1:
            return None
        out: list[str] = []
        for root in holder.nodes:
            for n in ast.walk(root):  # a closure or a lambda inside the holder uses it as well
                if not (isinstance(n, ast.Name) and n.id == names[0] and isinstance(n.ctx, ast.Load)):
                    continue
                above = self.parent_of.get(id(n))
                if isinstance(above, ast.Call) and above.func is n:
                    arg = self._first_arg(above)
                    t = self._text(holder, arg) if arg is not None else None
                elif isinstance(above, ast.Call):
                    slot = self._slot(above, n)
                    t = self._callable_texts(*slot) if slot else None
                else:
                    return None
                if t is None:
                    return None
                out.extend(t)
        return out or None

    def _slot(self, call: ast.Call, arg: ast.AST) -> tuple[Fn, str] | None:
        """The function a call hands `arg` to, and the parameter that receives it."""
        rec = self.rec_of.get(id(call))
        target = self.funcs.get(rec.target) if rec is not None and rec.target else None
        if target is None or len(target.nodes) != 1 or any(isinstance(a, ast.Starred) for a in call.args):
            return None
        names = params_of(target.nodes[0])
        drop = 1 if target.cls and names and names[0] in ("self", "cls") else 0
        visible = names[drop:]
        for i, a in enumerate(call.args):
            if a is arg and i < len(visible):
                return target, visible[i]
        for k in call.keywords:
            if k.value is arg and k.arg in visible:
                return target, str(k.arg)
        return None

    def _callable_texts(self, holder: Fn, param: str, depth: int = 0) -> list[str] | None:
        """The literal texts handed to the callable parameter `param` of `holder`: every call of it must
        give a readable text, and the parameter must not go anywhere else."""
        if depth > 4:
            return None
        every = sum(
            1
            for root in holder.nodes
            for n in ast.walk(root)
            if isinstance(n, ast.Name) and n.id == param and isinstance(n.ctx, ast.Load)
        )
        out: list[str] = []
        seen = 0
        for root in holder.nodes:
            for n in own(root):
                if not (isinstance(n, ast.Name) and n.id == param and isinstance(n.ctx, ast.Load)):
                    continue
                seen += 1
                above = self.parent_of.get(id(n))
                if isinstance(above, ast.Call) and above.func is n:
                    arg = self._first_arg(above)
                    t = self._text(holder, arg) if arg is not None else None
                    if t is not None and arg is not None:
                        for c in ast.walk(arg):
                            self.consumed.add(id(c))
                elif isinstance(above, ast.Call):
                    slot = self._slot(above, n)
                    t = self._callable_texts(slot[0], slot[1], depth + 1) if slot else None
                else:
                    return None
                if t is None:
                    return None
                out.extend(t)
        if seen != every:
            return None  # the callable is also used in a nested scope: not followed
        return out or None

    def _is_execution(self, call: ast.AST) -> bool:
        if not isinstance(call, ast.Call):
            return False
        if _name_of(call.func) in CALL_NAMES:
            return True
        rec = self.rec_of.get(id(call))
        return _name_of(call.func) == RUNNER and rec is not None and rec.target == RUNNER_UNIT

    def _placed(self, unit: Fn, node: ast.AST) -> bool:
        """The text is run by an execution call of this function: it is an argument of one (positional or
        by keyword), or it is put in a name that one of them takes (an assignment, a literal loop)."""
        above = self.parent_of.get(id(node))
        while isinstance(above, ast.BinOp | ast.JoinedStr | ast.FormattedValue | ast.Tuple | ast.List):
            above = self.parent_of.get(id(above))
        if isinstance(above, ast.keyword):
            above = self.parent_of.get(id(above))
        if self._is_execution(above):
            return True
        names: set[str] = set()
        for root in unit.nodes:
            for n in own(root):
                if self._is_execution(n):
                    assert isinstance(n, ast.Call)
                    for a in [*n.args, *[k.value for k in n.keywords]]:
                        names |= {x.id for x in ast.walk(a) if isinstance(x, ast.Name)}
        if isinstance(above, ast.Assign):
            return any(isinstance(t, ast.Name) and t.id in names for t in above.targets)
        if isinstance(above, ast.AnnAssign | ast.NamedExpr):
            return isinstance(above.target, ast.Name) and above.target.id in names
        if isinstance(above, ast.For):
            return isinstance(above.target, ast.Name) and above.target.id in names
        return False

    def _second_net(self, unit: Fn) -> None:
        for root in unit.nodes:
            if isinstance(root, ast.Module | ast.ClassDef):
                continue  # a constant is read where it is executed, not where it is defined
            docs: set[int] = set()
            for n in [root, *own(root)]:
                body = getattr(n, "body", None)
                if isinstance(body, list):
                    docs |= {
                        id(s.value)
                        for s in body
                        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
                    }
            for node in own(root):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                    continue
                if id(node) in docs or id(node) in self.consumed:
                    continue
                for schema, table in _literal_writes(node.value):
                    if table != "{}" and table not in NOT_TABLES and schema != "temp":
                        unit.writes.add(table)
                        run = self._placed(unit, node) and table in {t for _, t in unit.write_calls}
                        unit.columns.append((None, table, set_columns(node.value, table) if run else None))
                        unit.kinds.append((None, table, write_kinds(node.value, table) if run else None))
                        if not self._placed(unit, node):
                            unit.unplaced.add(table)
                            if unit.ident not in NAMED_TEXTS:
                                self._fail(unit, node, "a write text that no execution call of this function runs")


def package_sources(src: Path) -> dict[str, str]:
    """Every `*.py` under `src`; a folder that cannot be read raises."""

    def fail(error: OSError) -> None:
        raise error

    out: dict[str, str] = {}
    for folder, dirs, files in os.walk(src, onerror=fail):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".py"):
                path = Path(folder) / name
                out[str(path.relative_to(src))] = path.read_text(encoding="utf-8")
    return dict(sorted(out.items()))


def scan(src: Path) -> Scanner:
    scanner = Scanner()
    for module, text in package_sources(src).items():
        scanner.add_module(module, text)
    scanner.analyse()
    return scanner


__all__ = ["Fn", "Scanner", "package_sources", "scan"]
