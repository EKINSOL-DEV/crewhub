#!/usr/bin/env python3
"""CL-853 S4a: GOVERNED_TABLES, the generated check of the write journal's table declarations, and
its bites.

Every table of the migrated schema, the plugins' own migrations included, has exactly one
disposition: governed (`auth/write_catalogue.GOVERNED`), exempt with a reason and its columns
(`EXEMPT`, `PLUGIN_TABLES`) or pending (`PENDING`, a list that can only shrink against
`scripts/write-pending-baseline.txt`). A governed table's declaration must fit its schema: its
object, key and value columns exist, every primary key column is the object or the key, and its
column groups are non-empty, uniquely named and partition the columns. Every kind of miss is
planted in a bite and must be seen, with its own diagnostic.

Run from `services/api`: `.venv/bin/python ../../scripts/check_write_inventory.py`.
WRITE_INVENTORY (CL-853 B3a, `write_roads.py`) runs here too: the governed writers with a road that no
write scope covers, as pairs (writer, table), and the tables of other database files, each equal to its
pinned list (`write-pending-writers.txt`, `write-other-databases.txt`). SYSTEM_ACTIONS, the check of the
automation actions, is a later PR (B3b).
"""

from __future__ import annotations

import dataclasses
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

from crewhub_loops.auth import write_catalogue as cat  # noqa: E402
from crewhub_loops.db.migrate import migrate  # noqa: E402

import check_write_sites as cws  # noqa: E402
import write_roads as roads  # noqa: E402
import write_scan as ws  # noqa: E402

BASELINE = Path(__file__).resolve().parent / "write-pending-baseline.txt"
PENDING_WRITERS = Path(__file__).resolve().parent / "write-pending-writers.txt"
SCOPED_WRITERS = Path(__file__).resolve().parent / "write-scoped-writers.txt"
OTHER_DATABASES = Path(__file__).resolve().parent / "write-other-databases.txt"
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"


def build_schema() -> tuple[sqlite3.Connection, set[str], dict[str, str]]:
    """(a scratch database with everything applied, the core tables, plugin table -> plugin id)."""
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    core = tables_of(conn)
    owner: dict[str, str] = {}
    for folder in sorted((ROOT / "plugins").glob("*/migrations")):
        before = tables_of(conn)
        for path in sorted(folder.glob("*.sql")):
            conn.executescript(path.read_text(encoding="utf-8"))
        for table in tables_of(conn) - before:
            owner[table] = folder.parent.name
    return conn, core, owner


def tables_of(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def columns_of(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]  # noqa: S608


def baseline() -> frozenset[str]:
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return frozenset(x.strip() for x in lines if x.strip() and not x.startswith("#"))


@dataclasses.dataclass(frozen=True)
class Decl:
    """Everything the check compares with the schema."""

    governed: dict[str, cat.Governed]
    exempt: dict[str, cat.Exempt]
    plugin: dict[str, cat.Exempt]
    pending: frozenset[str]
    baseline: frozenset[str]


def live() -> Decl:
    return Decl(
        dict(cat.GOVERNED), dict(cat.EXEMPT), dict(cat.PLUGIN_TABLES), cat.PENDING, baseline()
    )


def _exempt_problems(
    conn: sqlite3.Connection, schema: set[str], what: str, table: str, e: cat.Exempt
) -> list[str]:
    out = []
    if not e.reason.strip():
        out.append(f"{what} {table}: an exemption needs a reason")
    if table in schema and sorted(e.columns) != sorted(columns_of(conn, table)):
        out.append(f"{what} {table}: the declared columns differ from the table's columns")
    return out


def check_governed_tables(
    conn: sqlite3.Connection, core: set[str], owner: dict[str, str], d: Decl
) -> list[str]:
    problems: list[str] = []
    schema = tables_of(conn)
    core_declared = [*d.governed, *d.exempt, *d.pending]
    for table in sorted(core - set(core_declared)):
        problems.append(f"table {table} has no disposition")
    for table in sorted(set(core_declared) - schema):
        problems.append(f"{table} is declared but is not a table of the schema")
    for table in sorted({t for t in core_declared if core_declared.count(t) > 1}):
        problems.append(f"table {table} has more than one disposition")
    for table in sorted(set(core_declared) & set(d.plugin)):
        problems.append(f"table {table} is declared as a core table and as a plugin table")
    plugin_tables = schema - core
    for table in sorted(plugin_tables - set(d.plugin)):
        problems.append(f"plugin table {table} is not declared in PLUGIN_TABLES")
    for table in sorted(set(d.plugin) - plugin_tables):
        problems.append(f"PLUGIN_TABLES names {table}, which no plugin migration creates")
    for table in sorted(plugin_tables & set(d.plugin)):
        prefix = "p_" + owner.get(table, "?").replace("-", "_") + "_"
        if not table.startswith(prefix):
            problems.append(
                f"plugin table {table} does not start with its plugin's prefix {prefix}"
            )
    for table, e in d.exempt.items():
        problems += _exempt_problems(conn, schema, "exempt table", table, e)
    for table, e in d.plugin.items():
        problems += _exempt_problems(conn, schema, "plugin table", table, e)
    for table in sorted(d.pending - d.baseline):
        problems.append(f"pending table {table} is not in the baseline: PENDING only shrinks")
    for table, g in d.governed.items():
        if table not in schema:
            continue
        columns = columns_of(conn, table)
        names = [n for n, _ in g.groups]
        grouped = [c for _, cols in g.groups for c in cols]
        if g.groups and (sorted(grouped) != sorted(columns) or len(grouped) != len(set(grouped))):
            problems.append(f"{table}: the column groups are not a partition of its columns")
        if len(names) != len(set(names)) or any(not n.strip() for n in names):
            problems.append(f"{table}: group names must be unique and non-empty")
        if any(not cols for _, cols in g.groups):
            problems.append(f"{table}: a column group holds no column")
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


# -- the bites: each plants a miss and requires its own diagnostic -------------------------------


def _copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    out = sqlite3.connect(":memory:")
    conn.backup(out)
    return out


def _bites(conn: sqlite3.Connection, core: set[str], owner: dict[str, str]) -> list[str]:
    fails: list[str] = []
    d = live()

    def expect(label: str, problems: list[str], needle: str) -> None:
        if not any(needle in p for p in problems):
            fails.append(f"{label}: not caught (wanted a problem saying {needle!r})")

    def run(
        decl: Decl | None = None,
        c: sqlite3.Connection | None = None,
        core_tables: set[str] | None = None,
        owners: dict[str, str] | None = None,
    ) -> list[str]:
        return check_governed_tables(c or conn, core_tables or core, owners or owner, decl or d)

    def with_gov(**changed: cat.Governed) -> Decl:
        return dataclasses.replace(d, governed={**d.governed, **changed})

    tickets = d.governed["tickets"]
    expect(
        "a column that does not exist",
        run(with_gov(tickets=cat.Governed("nope", None, None))),
        "does not exist",
    )
    new_core = _copy(conn)
    new_core.execute("CREATE TABLE zz_new_core (id TEXT PRIMARY KEY)")
    expect(
        "a new core table without a disposition",
        run(c=new_core, core_tables=core | {"zz_new_core"}),
        "table zz_new_core has no disposition",
    )
    new_plugin = _copy(conn)
    new_plugin.execute("CREATE TABLE p_git_cache (id TEXT PRIMARY KEY)")
    expect(
        "a validly prefixed new plugin table",
        run(c=new_plugin, owners={**owner, "p_git_cache": "git"}),
        "plugin table p_git_cache is not declared",
    )
    wrong = _copy(conn)
    wrong.execute("CREATE TABLE p_other_cache (id TEXT PRIMARY KEY)")
    declared = dataclasses.replace(
        d, plugin={**d.plugin, "p_other_cache": cat.Exempt("x", ("id",))}
    )
    expect(
        "a plugin table named for another plugin",
        run(declared, c=wrong, owners={**owner, "p_other_cache": "git"}),
        "does not start with its plugin's prefix",
    )
    widened = _copy(conn)
    widened.execute("ALTER TABLE p_git_search ADD COLUMN extra TEXT")
    expect("a new column of a plugin table", run(c=widened), "the declared columns differ")
    expect(
        "groups that miss a column",
        run(with_gov(tickets=cat.Governed("id", None, "status", (("a", ("id",)),)))),
        "partition",
    )
    rest = tuple(c for _, cs in tickets.groups for c in cs if c != "id")
    expect(
        "a duplicate group name",
        run(with_gov(tickets=cat.Governed("id", None, "status", (("s", ("id",)), ("s", rest))))),
        "unique and non-empty",
    )
    expect(
        "an empty column group",
        run(
            with_gov(
                tickets=cat.Governed("id", None, "status", (("all", (*rest, "id")), ("none", ())))
            )
        ),
        "holds no column",
    )
    expect(
        "a missing row key",
        run(with_gov(ticket_labels=cat.Governed("ticket_id", None, None))),
        "neither the object nor the key",
    )
    name, first = next(iter(d.exempt.items()))
    expect(
        "an empty exemption reason",
        run(dataclasses.replace(d, exempt={**d.exempt, name: cat.Exempt(" ", first.columns)})),
        "needs a reason",
    )
    expect(
        "exempted columns that are not the table's",
        run(dataclasses.replace(d, exempt={**d.exempt, name: cat.Exempt("x", first.columns[:-1])})),
        "the declared columns differ",
    )
    swapped = (d.pending - {sorted(d.pending)[0]}) | {"zz_same_size"}  # same count, new member
    expect(
        "a same-size substitution in PENDING",
        run(dataclasses.replace(d, pending=swapped)),
        "zz_same_size is not in the baseline",
    )
    return fails


def inventory(conn: sqlite3.Connection) -> list[str]:
    """WRITE_INVENTORY on the real package (`write_roads.py`): the pending writers and the other-database
    tables equal their pinned lists; nothing unreadable, nothing unlisted."""
    scanner = ws.scan(SRC)
    generic = frozenset(g.function for g in cws.parse_generic(cws.read_lines(cws.GENERIC))[0])
    known = (
        frozenset(cat.GOVERNED) | cat.PENDING | frozenset(cat.EXEMPT) | frozenset(cat.PLUGIN_TABLES)
    )
    closure = cws.trigger_closure(conn, frozenset(cat.GOVERNED))
    return roads.check(
        scanner,
        ws.package_sources(SRC),
        frozenset(cat.GOVERNED),
        known,
        roads.read_lines(PENDING_WRITERS),
        roads.read_lines(OTHER_DATABASES),
        generic,
        closure,
        roads.read_lines(SCOPED_WRITERS),
        cws.trigger_problems(conn),
    )


def main() -> int:
    conn, core, owner = build_schema()
    runs = {
        "GOVERNED_TABLES": check_governed_tables(conn, core, owner, live()),
        "WRITE_INVENTORY": inventory(conn),
        "BITES": _bites(conn, core, owner) + roads.bites(),
    }
    bad = 0
    for name, found in runs.items():
        print(f"{name}: {'ok' if not found else str(len(found)) + ' problem(s)'}")
        for p in found:
            print(f"  {p}")
        bad += len(found)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
