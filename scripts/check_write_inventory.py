#!/usr/bin/env python3
"""CL-853 S4: the three generated checks of the write journal (§3), plus their bites.

  GOVERNED_TABLES  every table of the migrated schema (the plugins' migrations included) has exactly
                   one disposition: governed, exempt (with a reason and its columns) or pending; a
                   governed table's declaration fits its schema; PENDING only shrinks.
  WRITE_INVENTORY  every function that writes a governed table, and every transaction holder that
                   reaches such a write, is listed with a disposition; SQL the scanner cannot
                   resolve, a table it does not know, a dynamic table name without a verified closed
                   set, a trigger that writes a governed table: each is a problem, never skipped.
  SYSTEM_ACTIONS   each automation action type (and the run's trace comment) maps every table its
                   handler reaches, triggers included, to the catalogue action that permits it; the
                   declared handlers are the ones `_apply` really dispatches to.
  BITES            every kind of miss above is planted in a fixture and must be seen.

The source scanner is `scripts/write_scan.py` (text and AST; nothing is run). Run from
`services/api`: `.venv/bin/python ../../scripts/check_write_inventory.py` (`--why` and
`--list-writers` print what the checks see).
"""

from __future__ import annotations

import ast
import dataclasses
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import write_scan as ws  # noqa: E402

from crewhub_loops.auth import write_catalogue as cat  # noqa: E402
from crewhub_loops.auth.permission_catalogue import ACTIONS  # noqa: E402
from crewhub_loops.db.migrate import migrate  # noqa: E402
from crewhub_loops.domain import automations  # noqa: E402

DISPOSITIONS = ("authorize", "exempt", "pending")


# -- the schema: core migrations, then every plugin's own migrations ----------------------


def build_schema() -> tuple[sqlite3.Connection, set[str]]:
    """(a scratch database with everything applied, the names of the core tables)."""
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    core = tables_of(conn)
    for path in sorted((ROOT / "plugins").glob("*/migrations/*.sql")):
        conn.executescript(path.read_text(encoding="utf-8"))
    return conn, core


def tables_of(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def columns_of(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]  # noqa: S608


def scan_package(tables: set[str], extra: dict[str, str] | None = None) -> ws.Scanner:
    sc = ws.Scanner(tables)
    sc.barriers = cat.BARRIERS
    for module, text in {**ws.package_sources(SRC), **(extra or {})}.items():
        sc.add_module(module, text)
    return sc


# -- GOVERNED_TABLES ----------------------------------------------------------------------------


def check_governed_tables(
    conn: sqlite3.Connection,
    core: set[str],
    governed: dict[str, cat.Governed],
    exempt: dict[str, cat.Exempt],
    prefixes: dict[str, str],
    pending: frozenset[str],
    pending_ceiling: int,
) -> list[str]:
    problems: list[str] = []
    schema = tables_of(conn)
    declared = [*governed, *exempt, *pending]
    for table in sorted(schema - set(declared)):
        if table in core or not any(table.startswith(p) for p in prefixes):
            problems.append(f"table {table} has no disposition")
    for table in sorted(set(declared) - schema):
        problems.append(f"{table} is declared but is not a table of the schema")
    for table in sorted({t for t in declared if declared.count(t) > 1}):
        problems.append(f"table {table} has more than one disposition")
    for table in sorted(schema - core):  # a plugin's table
        if not any(table.startswith(p) for p in prefixes):
            problems.append(f"plugin table {table} is not named with a known prefix")
    for table in sorted(core):
        if any(table.startswith(p) for p in prefixes):
            problems.append(f"core table {table} is named like a plugin table")
    for prefix, why in prefixes.items():
        if not why.strip():
            problems.append(f"the prefix {prefix} has no reason")
    if len(pending) > pending_ceiling:
        problems.append(f"PENDING holds {len(pending)} tables, above its ceiling {pending_ceiling}")
    for table, e in exempt.items():
        if not e.reason.strip():
            problems.append(f"{table}: an exemption needs a reason")
        if table in schema and sorted(e.columns) != sorted(columns_of(conn, table)):
            problems.append(f"{table}: the exempted columns differ from the table's columns")
    for table, g in governed.items():
        if table not in schema:
            continue
        columns = columns_of(conn, table)
        names = [n for n, _ in g.groups]
        grouped = [c for _, cols in g.groups for c in cols]
        if g.groups and (sorted(grouped) != sorted(columns) or len(grouped) != len(set(grouped))):
            problems.append(f"{table}: the column groups are not a partition of its columns")
        if len(names) != len(set(names)) or any(not n.strip() for n in names):
            problems.append(f"{table}: group names must be unique and non-empty")
        for label, col in (("object", g.object_col), ("key", g.key_col), ("value", g.value_col)):
            if col is not None and col not in columns:
                problems.append(f"{table}: the {label} column {col} does not exist")
        info = list(conn.execute(f"PRAGMA table_info({table})"))  # noqa: S608
        pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
        if not pk:
            problems.append(f"{table}: a governed table needs a primary key")
        for col in pk:
            if col not in (g.object_col, g.key_col):
                problems.append(
                    f"{table}: the primary key column {col} is neither the object nor the key"
                )
    return problems


# -- WRITE_INVENTORY ----------------------------------------------------------------------------


def required_writers(
    sc: ws.Scanner, governed: set[str], closed: dict[str, tuple[str, ...]]
) -> set[str]:
    """Functions that write a governed table with their own SQL, and every function that holds a
    transaction and reaches such a write (through the calls the scanner can resolve)."""
    found: set[str] = set()
    for ident, fn in sc.funcs.items():
        if fn.writes & governed or set(closed.get(ident, ())) & governed:
            found.add(ident)
        elif fn.holds and sc.reach(ident, closed)[0] & governed:
            found.add(ident)
    return found


def _opens_scope(sc: ws.Scanner, ident: str, callers: dict[str, set[str]]) -> bool:
    """A scope (`authorize`) is opened by the function, within three callers above it, or by a
    helper one of those calls (`_move_scope` returns the scope its caller enters)."""
    chain = {ident} | _callers_up(callers, ident, 3)
    near = set(chain) | sc.reach(ident)[1]  # a holder opens it in what it calls
    for c in chain:
        if c in sc.funcs:
            near.update(sc.edges(sc.funcs[c]))
    return any(call[2] == "authorize" for c in near if c in sc.funcs for call in sc.funcs[c].calls)


def _callers_up(callers: dict[str, set[str]], ident: str, depth: int) -> set[str]:
    seen: set[str] = set()
    todo = [(ident, 0)]
    while todo:
        cur, d = todo.pop()
        if d >= depth:
            continue
        for c in callers.get(cur, ()):
            if c not in seen:
                seen.add(c)
                todo.append((c, d + 1))
    return seen


def check_write_inventory(
    sc: ws.Scanner,
    schema: set[str],
    governed: set[str],
    writers: dict[str, tuple[str, str]],
    closed: dict[str, tuple[str, ...]],
    unresolved_ok: dict[str, str],
    other_tables: dict[str, str],
    pending_writers_ceiling: int,
    sources: dict[str, str],
) -> list[str]:
    problems: list[str] = []
    found = required_writers(sc, governed, closed)
    for ident in sorted(found - set(writers)):
        problems.append(f"{ident} writes a governed table (or reaches one) and is not listed")
    for ident in sorted(set(writers) - found):
        problems.append(f"{ident} is listed but neither writes nor reaches a governed table")
    for ident, (disposition, why) in writers.items():
        if disposition not in DISPOSITIONS or not why.strip():
            problems.append(f"{ident}: a disposition ({', '.join(DISPOSITIONS)}) and a reason")
    pending = sum(1 for d, _ in writers.values() if d == "pending")
    if pending > pending_writers_ceiling:
        problems.append(f"{pending} pending writers, above the ceiling {pending_writers_ceiling}")
    callers = sc.callers()
    for ident, (disposition, _) in writers.items():
        if (
            disposition == "authorize"
            and ident in sc.funcs
            and not _opens_scope(sc, ident, callers)
        ):
            problems.append(f"{ident} is marked authorize but no scope is opened at or above it")
    for ident, fn in sorted(sc.funcs.items()):
        if fn.unresolved and ident not in unresolved_ok:
            problems.append(f"{ident} executes SQL the scanner cannot resolve")
        for name in sorted(fn.unknown):
            if name not in other_tables:
                problems.append(f"{ident} writes {name}, which is no table of the schema")
        if fn.dynamic and ident not in closed:
            problems.append(f"{ident} builds a table name at run time and declares no closed set")
    for ident in unresolved_ok:
        if ident not in sc.funcs or not sc.funcs[ident].unresolved:
            problems.append(f"{ident} is in UNRESOLVED_OK but has no unresolved SQL")
    for ident, tables in closed.items():
        fn = sc.funcs.get(ident)
        if fn is None or not fn.dynamic:
            problems.append(f"{ident} declares a closed set but builds no table name at run time")
            continue
        text = sources.get(fn.module, "")
        for table in tables:
            if table not in schema:
                problems.append(f"{ident}: the closed set names {table}, which is no table")
            elif f'"{table}"' not in text and f"'{table}'" not in text:
                problems.append(f"{ident}: {table} of its closed set is not named in {fn.module}")
            if table in governed and ident not in writers:
                problems.append(f"{ident}: its closed set names the governed table {table}")
    return problems


def triggers_of(conn: sqlite3.Connection) -> list[tuple[str, str, set[str]]]:
    out = []
    for name, table, sql in conn.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'trigger'"
    ):
        body = sql.split("BEGIN", 1)[-1]
        out.append((name, table, {m.group(1).lower() for m in ws.WRITE_SQL.finditer(body)}))
    return out


def check_triggers(
    conn: sqlite3.Connection, governed: set[str], listed: dict[str, tuple[str, str]]
) -> list[str]:
    problems: list[str] = []
    writing = {n for n, _tbl, wr in triggers_of(conn) if wr & governed}
    for name in sorted(writing - set(listed)):
        problems.append(f"the trigger {name} writes a governed table and is not in TRIGGERS")
    for name in sorted(set(listed) - writing):
        problems.append(f"{name} is in TRIGGERS but writes no governed table")
    for name, (disposition, why) in listed.items():
        if disposition not in DISPOSITIONS or not why.strip():
            problems.append(f"trigger {name}: a disposition and a reason")
    return problems


# -- SYSTEM_ACTIONS -----------------------------------------------------------------------------


def dispatch_of(source: str, function: str) -> dict[str, str]:
    """`if action["type"] == "x": return _apply_x(...)` of one function -> {type: handler name};
    the final `return` that follows no test is the remaining type's handler (key `""`)."""
    name = function.split(":", 1)[1]
    out: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.FunctionDef) and node.name == name):
            continue
        for stmt in node.body:
            if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Compare):
                const, ret = stmt.test.comparators[0], stmt.body[-1]
                if isinstance(const, ast.Constant) and isinstance(ret, ast.Return):
                    call = ret.value
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                        out[str(const.value)] = call.func.id
            elif isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
                if isinstance(stmt.value.func, ast.Name):
                    out[""] = stmt.value.func.id
    return out


def trigger_closure(tables: set[str], trg: list[tuple[str, str, set[str]]]) -> set[str]:
    out = set(tables)
    changed = True
    while changed:
        changed = False
        for _name, table, wrote in trg:
            if table in out and not wrote <= out:
                out |= wrote
                changed = True
    return out


def check_system_actions(
    sc: ws.Scanner,
    conn: sqlite3.Connection,
    mapping: dict[str, cat.SystemAction],
    run_trace: cat.SystemAction,
    dispatch_function: str,
    sources: dict[str, str],
    catalogue_ids: set[str],
    action_types: tuple[str, ...],
    action_tables: dict[str, tuple[str, ...]],
    closed: dict[str, tuple[str, ...]],
    ignored: set[str],
) -> list[str]:
    problems: list[str] = []
    if set(mapping) != set(action_types):
        problems.append(
            f"the mapped action types {sorted(mapping)} differ from {sorted(action_types)}"
        )
    if "move" in mapping or any("move" in a for m in mapping.values() for a in m.actions):
        problems.append("a move is not an automation action (automations.py)")
    module = dispatch_function.split(":", 1)[0]
    real = dispatch_of(sources.get(module, ""), dispatch_function)
    leftover = [t for t in action_types if t not in real]
    for atype, m in mapping.items():
        wanted = real.get(atype)
        if wanted is None and len(leftover) == 1 and atype in leftover:
            wanted = real.get("")
        if wanted is None:
            problems.append(f"{atype}: `_apply` has no branch the check can read for it")
        elif m.handler.split(":", 1)[1] != wanted:
            problems.append(f"{atype}: declared handler {m.handler}, but `_apply` runs {wanted}")
    trg = triggers_of(conn)
    for label, m in [*mapping.items(), ("(run trace)", run_trace)]:
        if m.handler not in sc.funcs:
            problems.append(f"{label}: the handler {m.handler} does not exist")
            continue
        reached, funcs = sc.reach(m.handler, closed)
        if any(sc.funcs[f].dynamic and f not in closed for f in funcs):
            problems.append(f"{label}: a handler path builds a table name at run time")
        full = trigger_closure(reached, trg) - cat.BOOKKEEPING - ignored
        declared = [t for t, _ in m.writes]
        for table in sorted(full - set(declared)):
            problems.append(f"{label}: reaches {table} (or a trigger writes it), not mapped")
        for table in sorted(set(declared) - full):
            problems.append(f"{label}: maps {table}, which its handler does not reach")
        if len(declared) != len(set(declared)):
            problems.append(f"{label}: a table is mapped to more than one action")
        for table, action in m.writes:
            if action not in catalogue_ids:
                problems.append(f"{label}: {action} is not a catalogue action")
            elif table not in action_tables.get(action, ()):
                problems.append(f"{label}: {action} does not permit {table}")
    return problems


# -- the bites: each plants a miss and requires the check to see it -------------------------------


@dataclasses.dataclass
class Fixture:
    conn: sqlite3.Connection
    core: set[str]
    sc: ws.Scanner
    sources: dict[str, str]
    schema: set[str]


def _copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    out = sqlite3.connect(":memory:")
    conn.backup(out)
    return out


def _bites(fx: Fixture) -> list[str]:
    fails: list[str] = []
    governed, exempt, pending = dict(cat.GOVERNED), dict(cat.EXEMPT), cat.PENDING

    def expect(label: str, problems: list[str], needle: str) -> None:
        if not any(needle in p for p in problems):
            fails.append(f"{label}: not caught (wanted a problem naming {needle!r})")

    def gt(**kw: object) -> list[str]:
        args: dict[str, object] = {
            "conn": fx.conn,
            "core": fx.core,
            "governed": governed,
            "exempt": exempt,
            "prefixes": dict(cat.EXEMPT_PREFIXES),
            "pending": pending,
            "pending_ceiling": cat.PENDING_CEILING,
        }
        args.update(kw)
        return check_governed_tables(**args)  # type: ignore[arg-type]

    tickets = cat.GOVERNED["tickets"]
    expect(
        "GOVERNED_TABLES column that does not exist",
        gt(governed={**governed, "tickets": cat.Governed("nope", None, None)}),
        "does not exist",
    )
    extra = _copy(fx.conn)
    extra.execute("CREATE TABLE zz_bite_unclassified (id TEXT PRIMARY KEY)")
    expect("GOVERNED_TABLES table without a disposition", gt(conn=extra), "zz_bite_unclassified")
    expect(
        "GOVERNED_TABLES plugin table without a known prefix",
        gt(conn=extra, core=fx.core, pending=pending | {"zz_bite_unclassified"}),
        "known prefix",
    )
    expect(
        "GOVERNED_TABLES groups that miss a column",
        gt(
            governed={
                **governed,
                "tickets": cat.Governed("id", None, "status", (("a", ("id",)),)),
            }
        ),
        "partition",
    )
    rest = tuple(c for _, cs in tickets.groups for c in cs if c != "id")
    dup = cat.Governed("id", None, "status", (("same", ("id",)), ("same", rest)))
    expect(
        "GOVERNED_TABLES duplicate group name", gt(governed={**governed, "tickets": dup}), "unique"
    )
    expect(
        "GOVERNED_TABLES missing row key",
        gt(governed={**governed, "ticket_labels": cat.Governed("ticket_id", None, None)}),
        "neither the object nor the key",
    )
    name, first = next(iter(exempt.items()))
    expect(
        "GOVERNED_TABLES empty exemption reason",
        gt(exempt={**exempt, name: cat.Exempt(" ", first.columns)}),
        "needs a reason",
    )
    expect(
        "GOVERNED_TABLES exempted columns that are not the table's",
        gt(exempt={**exempt, name: cat.Exempt("x", first.columns[:-1])}),
        "exempted columns",
    )
    expect("GOVERNED_TABLES a ratchet that is exceeded", gt(pending_ceiling=0), "ceiling")

    writers = dict(cat.WRITERS)

    def wi(sc: ws.Scanner | None = None, **kw: object) -> list[str]:
        args: dict[str, object] = {
            "sc": sc or fx.sc,
            "schema": fx.schema,
            "governed": set(governed),
            "writers": writers,
            "closed": dict(cat.CLOSED_SETS),
            "unresolved_ok": dict(cat.UNRESOLVED_OK),
            "other_tables": dict(cat.OTHER_DATABASE_TABLES),
            "pending_writers_ceiling": cat.PENDING_WRITERS_CEILING,
            "sources": fx.sources,
        }
        args.update(kw)
        return check_write_inventory(**args)  # type: ignore[arg-type]

    def planted(source: str) -> ws.Scanner:
        return scan_package(fx.schema, {"planted.py": source})

    victim = "domain/tickets.py:update_ticket"
    expect(
        "WRITE_INVENTORY an unlisted writer",
        wi(writers={k: v for k, v in writers.items() if k != victim}),
        victim,
    )
    expect(
        "WRITE_INVENTORY a table name built at run time",
        wi(planted("def f(tx, t):\n    tx.execute(f'UPDATE {t} SET a = 1')\n")),
        "run time",
    )
    expect(
        "WRITE_INVENTORY SQL the scanner cannot resolve",
        wi(planted("def f(tx, sql):\n    tx.execute(sql)\n")),
        "cannot resolve",
    )
    expect(
        "WRITE_INVENTORY an unknown table",
        wi(planted("def f(tx):\n    tx.execute('UPDATE no_such_table SET a = 1')\n")),
        "no_such_table",
    )
    quoted = 'def f(tx):\n    tx.execute(\'UPDATE "main"."tickets" SET version = 1\')\n'
    expect("WRITE_INVENTORY a quoted and qualified write", wi(planted(quoted)), "planted.py:f")
    const = "Q = 'DELETE FROM ticket_labels WHERE 1'\ndef f(tx):\n    tx.execute(Q)\n"
    expect("WRITE_INVENTORY SQL kept in a module constant", wi(planted(const)), "planted.py:f")
    concat = "def f(tx):\n    tx.execute('UPDATE tick' + 'ets SET a = 1')\n"
    expect("WRITE_INVENTORY a concatenated statement", wi(planted(concat)), "planted.py:f")
    indirect = (
        "from crewhub_loops.domain.tickets import update_ticket\n"
        "def entry(db):\n    with db.write() as conn:\n        update_ticket(conn)\n"
    )
    expect(
        "WRITE_INVENTORY an indirect writer (a holder reaching a write)",
        wi(planted(indirect)),
        "planted.py:entry",
    )
    expect(
        "WRITE_INVENTORY a closed set that names no table of the module",
        wi(closed={**cat.CLOSED_SETS, "domain/inventory.py:_write": ("labels",)}),
        "not named",
    )
    expect("WRITE_INVENTORY a ratchet that is exceeded", wi(pending_writers_ceiling=0), "ceiling")
    nowhere = planted("def _apply_move(tx):\n    tx.execute('UPDATE tickets SET a = 1')\n")
    expect(
        "WRITE_INVENTORY authorize without a scope",
        wi(nowhere, writers={**writers, "planted.py:_apply_move": ("authorize", "x")}),
        "no scope is opened",
    )
    trg = _copy(fx.conn)
    trg.execute(
        "CREATE TRIGGER zz_bite AFTER INSERT ON labels BEGIN "
        "UPDATE tickets SET version = version WHERE 0; END"
    )
    expect(
        "WRITE_INVENTORY a trigger that writes a governed table",
        check_triggers(trg, set(governed), dict(cat.TRIGGERS)),
        "zz_bite",
    )

    ids = {a.id for a in ACTIONS}

    def sa(**kw: object) -> list[str]:
        args: dict[str, object] = {
            "sc": fx.sc,
            "conn": fx.conn,
            "mapping": dict(cat.SYSTEM_ACTIONS),
            "run_trace": cat.RUN_TRACE,
            "dispatch_function": cat.DISPATCH,
            "sources": fx.sources,
            "catalogue_ids": ids,
            "action_types": tuple(automations.ACTION_TYPES),
            "action_tables": dict(cat.ACTION_TABLES),
            "closed": dict(cat.CLOSED_SETS),
            "ignored": set(cat.EXEMPT),
        }
        args.update(kw)
        return check_system_actions(**args)  # type: ignore[arg-type]

    key = "add_label"
    base = cat.SYSTEM_ACTIONS[key]
    swapped = ((base.writes[0][0], "ticket.progress"), *base.writes[1:])
    other = cat.SYSTEM_ACTIONS["send_to"]
    expect(
        "SYSTEM_ACTIONS an unmapped action type",
        sa(mapping={k: v for k, v in cat.SYSTEM_ACTIONS.items() if k != key}),
        "differ",
    )
    expect(
        "SYSTEM_ACTIONS a table reached but not mapped",
        sa(mapping={**cat.SYSTEM_ACTIONS, key: cat.SystemAction(base.handler, base.writes[1:])}),
        "not mapped",
    )
    expect(
        "SYSTEM_ACTIONS a table mapped to an action that does not permit it",
        sa(mapping={**cat.SYSTEM_ACTIONS, key: cat.SystemAction(base.handler, swapped)}),
        "does not permit",
    )
    expect(
        "SYSTEM_ACTIONS a declared handler the dispatch does not run",
        sa(mapping={**cat.SYSTEM_ACTIONS, key: cat.SystemAction(other.handler, base.writes)}),
        "but `_apply` runs",
    )
    expect(
        "SYSTEM_ACTIONS the trace comment dropped",
        sa(run_trace=cat.SystemAction(cat.RUN_TRACE.handler, ())),
        "not mapped",
    )
    return fails


# -- the run ------------------------------------------------------------------------------------


def main(argv: list[str]) -> int:
    conn, core = build_schema()
    schema = tables_of(conn)
    sources = ws.package_sources(SRC)
    sc = scan_package(schema)
    governed = set(cat.GOVERNED)
    if "--why" in argv:
        for atype, m in [*cat.SYSTEM_ACTIONS.items(), ("(run trace)", cat.RUN_TRACE)]:
            print(atype, sorted(sc.reach(m.handler, cat.CLOSED_SETS)[0]))
        return 0
    if "--list-writers" in argv:
        for ident in sorted(required_writers(sc, governed, cat.CLOSED_SETS)):
            print(ident)
        return 0
    runs = {
        "GOVERNED_TABLES": check_governed_tables(
            conn,
            core,
            dict(cat.GOVERNED),
            dict(cat.EXEMPT),
            dict(cat.EXEMPT_PREFIXES),
            cat.PENDING,
            cat.PENDING_CEILING,
        ),
        "WRITE_INVENTORY": check_write_inventory(
            sc,
            schema,
            governed,
            cat.WRITERS,
            dict(cat.CLOSED_SETS),
            dict(cat.UNRESOLVED_OK),
            dict(cat.OTHER_DATABASE_TABLES),
            cat.PENDING_WRITERS_CEILING,
            sources,
        )
        + check_triggers(conn, governed, dict(cat.TRIGGERS)),
        "SYSTEM_ACTIONS": check_system_actions(
            sc,
            conn,
            dict(cat.SYSTEM_ACTIONS),
            cat.RUN_TRACE,
            cat.DISPATCH,
            sources,
            {a.id for a in ACTIONS},
            tuple(automations.ACTION_TYPES),
            dict(cat.ACTION_TABLES),
            dict(cat.CLOSED_SETS),
            set(cat.EXEMPT),
        ),
        "BITES": _bites(Fixture(conn, core, sc, sources, schema)),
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
