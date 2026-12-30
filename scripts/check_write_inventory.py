#!/usr/bin/env python3
"""CL-853 S4a: GOVERNED_TABLES, the generated check of the write journal's table declarations, and
its bites.

Every table of the migrated schema, the plugins' own migrations included, has exactly one
disposition: governed (`auth/write_catalogue.governed_tables`), exempt with a reason and its columns
(`EXEMPT`, `PLUGIN_TABLES`) or pending (`PENDING`, a list that can only shrink against
`scripts/write-pending-baseline.txt`). A governed table's declaration must fit its schema: its
object, key and value columns exist, every primary key column is the object or the key, and its
column groups are non-empty, uniquely named and partition the columns. Every kind of miss is
planted in a bite and must be seen, with its own diagnostic.

Run from `services/api`: `.venv/bin/python ../../scripts/check_write_inventory.py`.
WRITE_INVENTORY (CL-853 B3a, `write_roads.py`) compares the governed writers with a road that
no write scope covers, as pairs (writer, table), and the tables of other database files against
their pins (`write-pending-writers.txt`, `write-other-databases.txt`). SYSTEM_ACTIONS (B3b) compares
the closed automation actions with their declared governed effects, through helpers and triggers.
EDIT_HISTORY verifies the sole history inserts beside edits to live records.
REFERENCE_TABLES verifies that four foreign-key vocabularies have only their original seed writes.
FROZEN_TABLES verifies that three legacy tables have no row writers or new schema changes.
EVIDENCE (CL-935) refuses a call of the five shared ticket writers without the argument that says
which action it is. A variable that turns out to be None is left to the strict check at run time, and
so is a new helper that takes the argument as optional itself: add it to `EVIDENCE`.
BITES plants misses for GOVERNED_TABLES, WRITE_INVENTORY and EVIDENCE. The API tests plant those of
the other four: `test_write_edit_history.py`, `test_write_reference_tables.py`,
`test_write_frozen_tables.py` and `test_write_inventory.py` (SYSTEM_ACTIONS).
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import re
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

import check_write_sites as cws  # noqa: E402
import write_roads as roads  # noqa: E402
import write_scan as ws  # noqa: E402
import write_tables as tables  # noqa: E402
from crewhub_loops.auth import write_catalogue as cat  # noqa: E402
from crewhub_loops.db.migrate import MIGRATIONS_DIR, migrate, statements  # noqa: E402
from files_in import files_in  # noqa: E402

BASELINE = Path(__file__).resolve().parent / "write-pending-baseline.txt"
PENDING_WRITERS = Path(__file__).resolve().parent / "write-pending-writers.txt"
SCOPED_WRITERS = Path(__file__).resolve().parent / "write-scoped-writers.txt"
OTHER_DATABASES = Path(__file__).resolve().parent / "write-other-databases.txt"
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"

# CL-935: the ticket writers whose evidence is an optional argument, and that argument.
EVIDENCE = {
    "domain/ticket_write.py::change_ticket": "intent",
    "domain/waits.py::record_asker": "intent",
    "domain/waits.py::park_on": "intent",
    "domain/labels.py::clear_awaiting_deploy": "removal",
    "domain/board.py::_apply_move": "removal",
}
EVIDENCE_EXCEPTIONS: frozenset[str] = frozenset()  # callers, as `domain/file.py::function`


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
        dict(cat.governed_tables()), dict(cat.EXEMPT), dict(cat.PLUGIN_TABLES), cat.PENDING, baseline()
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
    governed_plugins = set(cat.GOVERNED_PLUGINS)
    for table in sorted(governed_plugins):
        if table not in d.governed or table in cat.GOVERNED or table not in plugin_tables:
            problems.append(f"plugin table {table} must be separately governed and plugin-owned")
    plugin_declared = set(d.plugin) | governed_plugins
    for table in sorted(plugin_tables - plugin_declared):
        problems.append(f"plugin table {table} is not declared in PLUGIN_TABLES")
    for table in sorted(set(d.plugin) - plugin_tables):
        problems.append(f"PLUGIN_TABLES names {table}, which no plugin migration creates")
    for table in sorted(plugin_tables & plugin_declared):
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
        named = [("object", g.object_col), *(("key", c) for c in g.key_cols), ("value", g.value_col)]
        for label, col in named:
            if col is not None and col not in columns:
                problems.append(f"{table}: the {label} column {col} does not exist")
        info = list(conn.execute(f"PRAGMA table_info({table})"))  # noqa: S608
        problems += [f"{table}: {p}" for p in g.key_problems({r[1]: r[2] for r in info})]
        pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
        if not pk:
            problems.append(f"{table}: a governed table needs a primary key")
        for col in pk:
            if col not in (g.object_col, *g.key_cols):
                problems.append(
                    f"{table}: the primary key column {col} is neither the object nor the key"
                )
    return problems


# Pin the names independently of the current application constants. A new vocabulary
# entry needs review even when the code and the rows in a new migration already agree.
_HISTORY = "106_history_fields_delivery_reasons.sql"
REFERENCE_SEEDS = {
    "automation_when_types": (
        "075_automation_when_types.sql",
        "created assigned moved archived release_published quiet",
    ),
    "owner_request_operations": (
        "098_owner_request_operations.sql",
        (
            "project.lead lead.new lead.key lane.set agent.remove remote.add remote.remove "
            "project.checkout"
        ),
    ),
    "ticket_history_fields": (
        _HISTORY,
        (
            "status assignee waiting_on title priority kind labels body project comment.edited "
            "comment.deleted link.added link.removed attachment.added archived release milestone "
            "held relation resolution subtask parked park_kept"
        ),
    ),
    "delivery_reasons": (
        _HISTORY,
        (
            "new_ticket assigned comment mention quick_ask planned release stalled unblocked "
            "dm lane report_comment scheduled"
        ),
    ),
}

# A name added later: exactly this line from exactly this file, after the first seed.
LATER_SEEDS = {
    "ticket_history_fields": (
        ("128_history_attachment_removed.sql", "attachment.removed"),
        ("131_history_comment_erased.sql", "comment.erased"),
        ("132_plugin_statuses.sql", "plugin_status"),
    )
}


def reference_migrations() -> Iterable[tuple[str, str]]:
    """Qualify plugin paths so only the named core migrations can supply seed statements."""
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        yield path.name, path.read_text(encoding="utf-8")
    for path in files_in(ROOT / "plugins", "*/migrations/*.sql"):
        yield str(path.relative_to(ROOT)), path.read_text(encoding="utf-8")


def seed_of(table: str, names: str) -> str:
    values = ", ".join(f"('{name}')" for name in names.split())
    return f"INSERT INTO {table} (id) VALUES {values};"  # noqa: S608


def check_reference_tables(
    conn: sqlite3.Connection, scanner: ws.Scanner, migrations: Iterable[tuple[str, str]]
) -> list[str]:
    """Require the literal seeds of each table and no other path to write it.

    WRITE_INVENTORY separately rejects unreadable SQL and unpinned generic executors.
    Check every inbound trigger here even if its own table has no known caller.
    """
    problems = []
    tables = frozenset(REFERENCE_SEEDS)
    for writer, hits in sorted(cws.governed_sites(scanner, tables, {}).items()):
        for table in sorted(hits):
            problems.append(f"{table}: application writer {writer}")
    for source, hits in sorted(cws.trigger_closure(conn, tables).items()):
        for table in sorted(hits):
            problems.append(f"{table}: trigger write from {source}")

    writes: dict[str, list[tuple[str, str]]] = {name: [] for name in tables}
    for path, script in migrations:
        for sql in statements(script):
            for _, table in ws.write_targets(sql):
                if table in tables:
                    writes[table].append((path, " ".join(ws.strip_comments(sql).split())))

    for table, (path, names) in REFERENCE_SEEDS.items():
        if table not in cat.EXEMPT or cat.EXEMPT[table].columns != ("id",):
            problems.append(f"{table}: missing id-only reference exemption")
        seeds = ((path, names), *LATER_SEEDS.get(table, ()))
        expected = [(source, seed_of(table, words)) for source, words in seeds]
        ids = [name for _, words in seeds for name in words.split()]
        if writes[table] != expected:
            wanted = " and ".join(source for source, _ in seeds)
            problems.append(f"{table}: expected only the original seed in {wanted}")
        # A foreign-key action writes the CHILD table when its parent changes.
        for fk in conn.execute("SELECT * FROM pragma_foreign_key_list(?, 'main')", (table,)):
            if any(action not in ("NO ACTION", "RESTRICT") for action in (fk[5], fk[6])):
                problems.append(f"{table}: mutating foreign key from {fk[2]}")
        columns = conn.execute(
            "SELECT name, type, pk, hidden FROM pragma_table_xinfo(?, 'main')", (table,)
        )
        if [tuple(row) for row in columns] != [("id", "TEXT", 1, 0)]:
            problems.append(f"{table}: expected only the id text primary key")
            continue
        rows = conn.execute(f'SELECT id FROM main."{table}" ORDER BY id')  # noqa: S608
        if [row[0] for row in rows] != sorted(ids):
            problems.append(f"{table}: rows differ from the original seed")
    return problems


# Only these history writers may append audit copies. Never grant their source tables
# an exemption from the journal, or allow the writer to choose an existing revision id.
EDIT_HISTORY = {
    "ticket_body_revisions": "domain/body_revisions.py::keep",
    "report_revisions": "domain/reports.py::keep",
    "project_type_revisions": "domain/project_type_store.py::_revision",
    "ticket_template_revisions": "domain/ticket_template_store.py::_revision",
    "automation_revisions": "domain/automations.py::_revision",
    "scheduled_task_revisions": "domain/scheduled_tasks.py::_revision",
}


def check_edit_history(
    conn: sqlite3.Connection, scanner: ws.Scanner, migrations: Iterable[tuple[str, str]]
) -> list[str]:
    """Require one plain INSERT per history table, with no second or indirect writer.

    The UPDATE and DELETE triggers alone do not rule out INSERT OR REPLACE. The
    writer must leave id to SQLite and use bound values for every copied column.
    """
    problems = []
    tables = frozenset(EDIT_HISTORY)
    for writer, hits in sorted(cws.governed_sites(scanner, tables, {}).items()):
        for table in sorted(hits):
            if EDIT_HISTORY[table] != writer:
                problems.append(f"{table}: unexpected history writer {writer}")
    for source, hits in sorted(cws.trigger_closure(conn, frozenset(tables_of(conn))).items()):
        for table in sorted(hits):
            if source in tables or table in tables:
                problems.append(f"{table}: trigger write from {source}")
    for path, script in migrations:
        for sql in statements(script):
            for _, table in ws.write_targets(sql):
                if table in tables:
                    problems.append(f"{table}: migration write in {path}")
    for table, writer in EDIT_HISTORY.items():
        for fk in conn.execute("SELECT * FROM pragma_foreign_key_list(?, 'main')", (table,)):
            if any(action not in ("NO ACTION", "RESTRICT") for action in (fk[5], fk[6])):
                problems.append(f"{table}: mutating foreign key from {fk[2]}")
        key = conn.execute(
            "SELECT name, type FROM pragma_table_xinfo(?, 'main') WHERE pk > 0", (table,)
        )
        if [tuple(row) for row in key] != [("id", "INTEGER")]:
            problems.append(f"{table}: expected a generated integer id")
        declaration = cat.EXEMPT.get(table)
        if declaration is None or declaration.columns[:1] != ("id",):
            problems.append(f"{table}: missing history exemption with generated id")
            continue
        fn = scanner.funcs.get(writer)
        calls = [call for call, name in fn.write_calls if name == table] if fn else []
        columns = declaration.columns[1:]
        values = ", ".join("?" for _ in columns)
        expected = " ".join(
            ("INSERT INTO", table, f"({', '.join(columns)})", "VALUES", f"({values})")
        )
        if not (
            fn is not None
            and fn.executions == 1
            and len(calls) == 1
            and isinstance(calls[0], ast.Call)
            and isinstance(calls[0].func, ast.Attribute)
            and calls[0].func.attr == "execute"
            and calls[0].args
            and isinstance(calls[0].args[0], ast.Constant)
            and calls[0].args[0].value == expected
        ):
            problems.append(f"{table}: expected one append in {writer}")
    return problems


# Keep these three names independent of the catalogue. A missing declaration must fail.
FROZEN_KEYS = {"agent_actions": "id", "remote_sessions": "session", "import_ledger": "source_key"}
# A direct schema catalogue edit could also change one of these tables without
# its name in the statement. In that case the frozen schema cannot be proven.
_FROZEN_WRITE_TARGETS = frozenset(FROZEN_KEYS) | {"sqlite_master", "sqlite_schema"}
# DROP TRIGGER and DROP INDEX can change the schema without naming their table.
_FROZEN_OBJECTS = set(FROZEN_KEYS) | {
    "uq_agent_actions_open_lane", "idx_agent_actions_lane", "idx_agent_actions_state",
    "uq_action_client", "trg_agent_actions_ins", "trg_agent_actions_bound",
    "trg_agent_actions_finished", "trg_agent_actions_del", "trg_action_client_bound",
}
# The DDL mentioning these objects, including validation triggers and foreign key
# references, in statement order per core file. Migration 028 adds client_id and
# 029 adds the two lease columns. The drain in 029 only reads the actions table.
# Pin the complete statements so a rebuild cannot silently erase historical rows
# while yielding exactly the same columns and empty tables on a new installation.
_FROZEN_DDL = {
    "001_init.sql": "949fe514212ef98e16141dabc3e6322455fcbb2575c6b38ccc3ca85c5415777f",
    "024_agents_schema.sql": "67f92a719cf2ffb12088b03ea3e59dfc6aaab422c115284fe754bed1f357962f",
    "028_admin_scope.sql": "509e44460333689c837fe8c948154b378228828a3b3268143030eb515e52b43a",
    "029_action_lease_boot.sql": "ae670f1ae17e5af7a234c594fced70b2e495ca5839e0c1a988afebafa6df54c7",
    "082_remote_sessions.sql": "a8850e3985fd05635de5853ed6127b0c2002b7f75e55250bed17a651a9738eef",
}


def _frozen_ddl(sql: str) -> set[str]:
    words = ws.sqlite_words(sql.lstrip("\ufeff"))
    if not words or words.split(maxsplit=1)[0].upper() not in ws.DDL_VERBS:
        return set()
    return _FROZEN_OBJECTS.intersection(re.findall(r"\w+", words.lower()))


def check_frozen_migrations(migrations: Iterable[tuple[str, str]]) -> list[str]:
    """Include plugin migrations and transient writes, even a trigger dropped before startup."""
    problems = []
    history: dict[str, list[str]] = {}
    for path, script in migrations:
        for sql in statements(script):
            for _, table in sorted(ws.write_targets(sql)):
                if table in _FROZEN_WRITE_TARGETS:
                    problems.append(f"{table}: migration write in {path}")
            if _frozen_ddl(sql):
                history.setdefault(path, []).append(ws.strip_comments(sql).strip())
    for path in sorted(history.keys() | _FROZEN_DDL.keys()):
        ddl = "\0".join(history.get(path, []))
        if hashlib.sha256(ddl.encode()).hexdigest() != _FROZEN_DDL.get(path):
            problems.append(f"{path}: unexpected or missing frozen schema DDL")
    return problems


def check_frozen_tables(fresh: sqlite3.Connection, scanner: ws.Scanner) -> list[str]:
    """Check only the freshly migrated scratch schema. Older databases may contain records."""
    problems = []
    tables = _FROZEN_WRITE_TARGETS
    for writer, hits in sorted(cws.governed_sites(scanner, tables, {}).items()):
        for table in sorted(hits):
            problems.append(f"{table}: application writer {writer}")
    for writer, unit in sorted(scanner.funcs.items()):
        for sql in sorted(unit.ddl):
            for name in sorted(_frozen_ddl(sql)):
                problems.append(f"{name}: application schema change in {writer}")
    # Include every trigger chain even when no application function starts it.
    for source, hits in sorted(cws.trigger_closure(fresh, tables).items()):
        for table in sorted(hits):
            problems.append(f"{table}: trigger write from {source}")
    for table, key in FROZEN_KEYS.items():
        declaration = cat.EXEMPT.get(table)
        if declaration is None or key not in declaration.columns:
            problems.append(f"{table}: missing frozen table declaration")
            continue
        # A cascade or SET action writes the child even without a SQL trigger.
        for fk in fresh.execute("SELECT * FROM pragma_foreign_key_list(?, 'main')", (table,)):
            if any(action not in ("NO ACTION", "RESTRICT") for action in (fk[5], fk[6])):
                problems.append(f"{table}: mutating foreign key from {fk[2]}")
        columns = fresh.execute(
            "SELECT name, type, pk, hidden FROM pragma_table_xinfo(?, 'main') ORDER BY cid", (table,)
        )
        types = {"expected_revision": "INTEGER", "attempt": "INTEGER", "lease_boot_expires": "REAL"}
        expected = [
            (name, types.get(name, "TEXT"), int(name == key), 0) for name in declaration.columns
        ]
        if [tuple(row) for row in columns] != expected:
            problems.append(f"{table}: unexpected frozen columns or primary key")
            continue
        if fresh.execute(f'SELECT 1 FROM main."{table}" LIMIT 1').fetchone():
            problems.append(f"{table}: unexpected rows on a fresh install")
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
    expect(
        "a governed plugin table lost its journal",
        run(dataclasses.replace(d, governed=dict(cat.GOVERNED))),
        "must be separately governed and plugin-owned",
    )
    expect(
        "a governed plugin table changed owner",
        run(owners={**owner, "p_intake_history": "other"}),
        "does not start with its plugin's prefix",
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
    several = _copy(conn)
    several.execute("CREATE TABLE zz_keys (id TEXT, a TEXT, b TEXT, raw BLOB, PRIMARY KEY (id, a, b))")
    for label, key, needle in (
        ("a key that names one column too few", ("a", "raw"), "b is neither the object nor the key"),
        ("a key column for raw bytes", ("a", "b", "raw"), "can hold raw bytes"),
        ("a key column named twice", ("a", "b", "b"), "each once"),
        ("the object as part of the key", ("id", "a", "b"), "without the object"),
    ):
        expect(label, run(with_gov(zz_keys=cat.Governed("id", key, None)), c=several), needle)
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


# B3b. The governed tables each action may reach, including through triggers and foreign-key actions.
# Pin the SQL writes separately. Only add_label writes ticket_labels itself. An empty set
# means no governed effect today, even though the action writes other tables. This inventory
# grants no permissions and does not change the journal.
SYSTEM_ACTIONS = {
    "add_label": frozenset({"tickets", "ticket_labels"}),
    "ask": frozenset({"tickets"}),
    "send_to": frozenset({"tickets"}),
    "ask_person": frozenset({"tickets"}),
    "add_checklist": frozenset(),
    "write_report": frozenset(),
}
DIRECT_ACTIONS = {
    "add_label": frozenset({"tickets", "ticket_labels"}),
    "ask": frozenset({"tickets"}),
    "send_to": frozenset({"tickets"}),
    "ask_person": frozenset({"tickets"}),
    "add_checklist": frozenset(),
    "write_report": frozenset(),
}
RULES = "domain/automations.py"
APPLY = "domain/automation_run.py::_apply"
TX_METHOD = "domain/tx.py::Tx."


def _action_types(scanner: ws.Scanner) -> set[str]:
    """Read the closed tuple without importing or running automations."""
    module = scanner.funcs.get(f"{RULES}::<module>")
    if not module or len(roads.Roads._bindings(module, "ACTION_TYPES")) != 1:
        return set()
    value = scanner.consts[RULES].get("ACTION_TYPES")
    if not isinstance(value, ast.Tuple):
        return set()
    names = {
        e.value
        for e in value.elts
        if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value
    }
    return names if len(names) == len(value.elts) else set()


def _dispatch_function(scanner: ws.Scanner, ident: str) -> ast.FunctionDef | None:
    """A dispatch name must still refer to its one ordinary module-level definition."""
    unit = scanner.funcs.get(ident)
    if not unit or len(unit.nodes) != 1:
        return None
    fn = unit.nodes[0]
    module = scanner.funcs[f"{unit.module}::<module>"]
    if (
        not isinstance(fn, ast.FunctionDef)
        or fn.decorator_list
        or scanner.parent_of.get(id(fn)) is not module.nodes[0]
        or roads.Roads._bindings(module, fn.name) != [fn]
        or any(isinstance(n, ast.Yield | ast.YieldFrom) for n in ws.own(fn))
    ):
        return None
    return fn


def _dispatch_problem(scanner: ws.Scanner, actions: set[str]) -> str | None:
    """Each branch calls its own handler. The final return covers the last type."""
    dispatcher = _dispatch_function(scanner, APPLY)
    if dispatcher is None:
        return "missing or ambiguous _apply dispatcher"
    unit = scanner.funcs[APPLY]
    body = dispatcher.body
    remaining = actions.copy()
    for stmt in body:
        match stmt:
            case ast.If(
                test=ast.Compare(
                    left=ast.Subscript(
                        value=ast.Name(id="action"), slice=ast.Constant(value="type")
                    ),
                    ops=[ast.Eq()],
                    comparators=[ast.Constant(value=str(kind))],
                ),
                body=[ast.Return(value=ast.Call() as call)],
                orelse=[],
            ):
                if kind not in remaining:
                    return f"unknown or duplicate dispatch for {kind}"
            case ast.Return(value=ast.Call() as call) if stmt is body[-1] and len(remaining) == 1:
                kind = next(iter(remaining))
            case _:
                return "unresolved _apply dispatcher"
        target = f"{APPLY}_{kind}"
        if (
            scanner.rec_of[id(call)].target != target
            or _dispatch_function(scanner, target) is None
            or not isinstance(call.func, ast.Name)
            or call.func.id in ws.params_of(dispatcher)
            or not call.args
            or not isinstance(call.args[0], ast.Name)
            or call.args[0].id != roads._first_param(unit)
        ):
            return f"{kind}: missing or misrouted handler"
        remaining.remove(kind)
    if remaining:
        return f"missing handler for {', '.join(sorted(remaining))}"
    if unit.problems or unit.writes or sum(r.unit is unit for r in scanner.recs) != len(actions):
        return "unresolved calls or writes in _apply dispatcher"
    return None


def _unused_hook(scanner: ws.Scanner, rec: ws.Rec, reached: set[str]) -> bool:
    """The report writer takes an optional callback. Only ignore a keyword-only hook defaulting
    to None that no caller reached by this action supplies (including via **kwargs)."""
    fn = rec.unit.nodes[0]
    if not isinstance(fn, ast.FunctionDef) or not isinstance(rec.node.func, ast.Name):
        return False
    for param, default in zip(fn.args.kwonlyargs, fn.args.kw_defaults, strict=True):
        if param.arg == rec.bare and isinstance(default, ast.Constant) and default.value is None:
            return not roads.Roads._bindings(rec.unit, rec.bare) and not any(
                kw.arg in (None, rec.bare)
                for caller in scanner.by_target[rec.unit.ident]
                if caller.unit.ident == APPLY or caller.unit.ident in reached
                for kw in caller.node.keywords
            )
    return False


def _transaction_names(scanner: ws.Scanner, fn: ws.Fn, parameter: str) -> set[str] | None:
    """Follow local aliases. Refuse forwarding shapes with no known argument slot."""
    names = {"tx", parameter}
    uses = [
        node
        for node in ws.own(fn.nodes[0])
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    ]
    while True:
        before = len(names)
        for use in uses:
            if use.id not in names:
                continue
            parent = scanner.parent_of.get(id(use))
            if isinstance(parent, ast.Attribute):
                # Reading a field is fine. A bound method can only be followed at its call.
                if TX_METHOD + parent.attr in scanner.funcs:
                    call = scanner.parent_of.get(id(parent))
                    if not isinstance(call, ast.Call) or call.func is not parent:
                        return None
                continue
            if isinstance(parent, ast.Call | ast.keyword):
                continue
            if not isinstance(parent, ast.Assign | ast.AnnAssign) or parent.value is not use:
                return None
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    return None
                names.add(target.id)
        if len(names) == before:
            return names


def _shadowed_helper(fn: ws.Fn, name: str) -> bool:
    """A local import is tied by the scanner. A rebinding can hide the actual callee."""
    if name in ws.params_of(fn.nodes[0]):
        return True
    bindings = roads.Roads._bindings(fn, name)
    return bool(bindings) and not (len(bindings) == 1 and isinstance(bindings[0], ast.alias))


def _action_effects(
    scanner: ws.Scanner, calls: dict[str, list[ws.Rec]], sites: dict[str, set[str]], action: str
) -> tuple[set[str], set[str], list[str]]:
    """Follow tied package calls and Tx methods. The SQL reader credits execution calls to
    their callers. A transaction handed to an unknown helper cannot count as no effect."""
    handler = f"{APPLY}_{action}"
    pending = {(handler, roads._first_param(scanner.funcs[handler]) or "tx")}
    reached: set[tuple[str, str]] = set()
    tables: set[str] = set()
    direct: set[str] = set()
    unknown: list[ws.Rec] = []
    problems: list[str] = []
    while pending:
        ident, parameter = pending.pop()
        if (ident, parameter) in reached:
            continue
        reached.add((ident, parameter))
        fn = scanner.funcs[ident]
        if len(fn.nodes) != 1 or fn.problems or fn.unplaced:
            problems.append(f"{action}: unresolved writer {ident}")
        tables.update(sites.get(ident, ()))
        direct.update(fn.writes)
        names = _transaction_names(scanner, fn, parameter)
        if names is None:
            problems.append(f"{action}: unresolved transaction reference in {ident}")
            names = {"tx", parameter}
        for rec in calls.get(ident, []):
            call = rec.node
            passed = [
                arg
                for arg in [*call.args, *(k.value for k in call.keywords)]
                if isinstance(arg, ast.Name) and arg.id in names
            ]
            if passed and isinstance(call.func, ast.Name) and _shadowed_helper(fn, rec.bare):
                unknown.append(rec)
                continue
            if rec.target:
                if not passed:
                    pending.add((rec.target, "tx"))
                for arg in passed:
                    slot = scanner._slot(call, arg)
                    if slot is None:
                        unknown.append(rec)
                    else:
                        pending.add((rec.target, slot[1]))
                continue
            if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
                receiver = call.func.value.id
                if receiver in names:
                    if rec.bare not in ws.CALL_NAMES:
                        target = TX_METHOD + rec.bare
                        method = scanner.funcs.get(target)
                        if method and (params := ws.params_of(method.nodes[0])):
                            pending.add((target, params[0]))
                        else:
                            unknown.append(rec)
                    continue
                # Approval and delegation lookups use the transaction as a dictionary key.
                obj = scanner.consts[fn.module].get(receiver)
                if (
                    rec.bare == "get"
                    and isinstance(obj, ast.Call)
                    and isinstance(obj.func, ast.Name)
                    and obj.func.id == "WeakKeyDictionary"
                ):
                    continue
            if passed:
                unknown.append(rec)
    callers = {ident for ident, _ in reached}
    for rec in unknown:
        if not _unused_hook(scanner, rec, callers):
            problems.append(f"{action}: unresolved transaction call {rec.unit.ident} -> {rec.bare}")
    return tables, direct.intersection(cat.governed_tables()), sorted(set(problems))


def check_system_actions(
    conn: sqlite3.Connection,
    scanner: ws.Scanner,
    declared: dict[str, frozenset[str]],
    direct: dict[str, frozenset[str]],
) -> list[str]:
    """Compare direct writes and the full trigger closure independently for each action."""
    actions = _action_types(scanner)
    if not actions:
        return ["ACTION_TYPES must be one non-empty tuple of unique literal names"]
    problems = [f"undeclared action {a}" for a in sorted(actions - declared.keys())]
    problems.extend(f"stale action {a}" for a in sorted(declared.keys() - actions))
    problems.extend(f"missing direct action {a}" for a in sorted(actions - direct.keys()))
    problems.extend(f"stale direct action {a}" for a in sorted(direct.keys() - actions))
    if problem := _dispatch_problem(scanner, actions):
        problems.append(problem)
    problems.extend(cws.trigger_problems(conn))
    if problems:
        return problems
    governed = frozenset(cat.governed_tables())
    sites = cws.governed_sites(scanner, governed, cws.trigger_closure(conn, governed))
    calls: dict[str, list[ws.Rec]] = {}
    for rec in scanner.recs:
        calls.setdefault(rec.unit.ident, []).append(rec)
    for action in sorted(actions):
        tables, writes, unresolved = _action_effects(scanner, calls, sites, action)
        problems.extend(unresolved)
        problems.extend(
            f"{action}: undeclared effect {t}" for t in sorted(tables - declared[action])
        )
        problems.extend(f"{action}: stale effect {t}" for t in sorted(declared[action] - tables))
        problems.extend(
            f"{action}: undeclared direct effect {t}" for t in sorted(writes - direct[action])
        )
        problems.extend(
            f"{action}: stale direct effect {t}" for t in sorted(direct[action] - writes)
        )
    return problems


def inventory(conn: sqlite3.Connection, scanner: ws.Scanner) -> list[str]:
    """WRITE_INVENTORY checks the real package's pending writers and other-database tables
    against the pinned lists. Every entry must be readable and accounted for."""
    generic = frozenset(g.function for g in cws.parse_generic(cws.read_lines(cws.GENERIC))[0])
    known = (
        frozenset(cat.governed_tables()) | cat.PENDING | frozenset(cat.EXEMPT) | frozenset(cat.PLUGIN_TABLES)
    )
    closure = cws.trigger_closure(conn, frozenset(cat.governed_tables()))
    return roads.check(
        scanner,
        ws.package_sources(SRC),
        frozenset(cat.governed_tables()),
        known,
        roads.read_lines(PENDING_WRITERS),
        roads.read_lines(OTHER_DATABASES),
        generic,
        closure,
        roads.read_lines(SCOPED_WRITERS),
        cws.trigger_problems(conn),
    )


def check_evidence(
    scanner: ws.Scanner, exceptions: frozenset[str] = EVIDENCE_EXCEPTIONS
) -> list[str]:
    """Every call of an `EVIDENCE` writer names its argument, and not as a literal None. The writers
    are found by their bare name; another name for one, or handing one on, would hide its calls."""
    wanted = {ident.partition("::")[2]: argument for ident, argument in EVIDENCE.items()}
    problems = [
        f"EVIDENCE: {ident} with an argument {argument} no longer exists"
        for ident, argument in EVIDENCE.items()
        if not any(
            isinstance(node, ast.FunctionDef)
            and any(a.arg == argument for a in node.args.kwonlyargs)
            for node in (scanner.funcs[ident].nodes if ident in scanner.funcs else ())
        )
    ]
    used = set()
    for module, tree in sorted(scanner.trees.items()):
        called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        for node in ast.walk(tree):
            why = name = ""
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
                given = [k.value for k in node.keywords if k.arg == wanted.get(name)]
                if not given:
                    why = f"without {wanted.get(name)}="
                elif isinstance(given[0], ast.Constant) and given[0].value is None:
                    why = f"with {wanted.get(name)}=None"
            elif isinstance(node, ast.Name | ast.Attribute) and id(node) not in called:
                name = node.id if isinstance(node, ast.Name) else node.attr
                why = "is not called here, so its calls cannot be read"
            elif isinstance(node, ast.alias) and node.asname not in (None, node.name):
                name, why = node.name, f"is renamed to {node.asname}, so its calls cannot be read"
            if name not in wanted or not why:
                continue
            rec = scanner.rec_of.get(id(node))
            if rec is not None and rec.unit.ident in exceptions:
                used.add(rec.unit.ident)
                continue
            problems.append(f"{module}:{node.lineno}: {name} {why}")
    problems.extend(f"stale evidence exception {ident}" for ident in sorted(exceptions - used))
    return problems


def _evidence_bites() -> list[str]:
    """One writer module per entry of `EVIDENCE`, and a caller that misses in every known way."""
    writers: dict[str, str] = {}
    for ident, argument in EVIDENCE.items():
        module, _, name = ident.partition("::")
        key = module.removesuffix(".py")
        writers[key] = writers.get(key, "") + f"def {name}(tx, *, {argument}=None): ...\n"
    good = "from crewhub_loops.domain.ticket_write import change_ticket\n"
    good += "def f(tx, i, kw): "
    cases = {
        "change_ticket(tx, intent=i)": "",
        "change_ticket(tx)": "caller.py:2: change_ticket without intent=",
        "change_ticket(tx, **kw)": "caller.py:2: change_ticket without intent=",
        "change_ticket(tx, intent=None)": "caller.py:2: change_ticket with intent=None",
        "g = change_ticket": "caller.py:2: change_ticket is not called here",
        "g = m.change_ticket": "caller.py:2: change_ticket is not called here",
        "from crewhub_loops.domain.ticket_write import change_ticket as g": "is renamed to g",
    }
    cases |= {
        f"m.{ident.partition('::')[2]}(tx)": f"without {argument}="
        for ident, argument in EVIDENCE.items()
    }
    fails = []
    for body, needle in cases.items():
        scanner, _ = roads.fixture_scan({**writers, "caller": good + body})
        found = check_evidence(scanner)
        if len(found) != bool(needle) or (needle and needle not in found[0]):
            fails.append(f"evidence, {body}: wanted {needle or 'no problem'!r}, got {found}")
        if body == "change_ticket(tx)" and check_evidence(scanner, frozenset({"caller.py::f"})):
            fails.append("evidence: an exception is not used")
    if "no longer exists" not in str(check_evidence(roads.fixture_scan({})[0])):
        fails.append("evidence: a writer that is gone is not seen")
    return fails


def table_words(conn: sqlite3.Connection, scanner: ws.Scanner) -> list[str]:
    """TABLE_WORDS: `write_tables.py` on the real package, its routes and its two lists."""
    return tables.check(
        conn,
        scanner,
        cat.PENDING,
        roads.read_lines(tables.WORDS),
        tables.open_roads(tables.ROUTES.read_text(encoding="utf-8")),
        tables.endpoints(),
        tables.BLIND,
        tables.OTHERS | tables.plugin_doors(tables.PLUGINS),
        tables.write_reach.KNOWN,
        tables.BY_OWN_RULE,
    )


def main() -> int:
    conn, core, owner = build_schema()
    scanner = ws.scan(SRC)
    runs = {
        "GOVERNED_TABLES": check_governed_tables(conn, core, owner, live()),
        "WRITE_INVENTORY": inventory(conn, scanner),
        "EDIT_HISTORY": check_edit_history(conn, scanner, reference_migrations()),
        "REFERENCE_TABLES": check_reference_tables(conn, scanner, reference_migrations()),
        "FROZEN_TABLES": check_frozen_tables(conn, scanner)
        + check_frozen_migrations(reference_migrations()),
        "SYSTEM_ACTIONS": check_system_actions(conn, scanner, SYSTEM_ACTIONS, DIRECT_ACTIONS),
        "EVIDENCE": check_evidence(scanner),
        "TABLE_WORDS": table_words(conn, scanner),
        "BITES": _bites(conn, core, owner) + roads.bites() + _evidence_bites() + tables.bites(),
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
