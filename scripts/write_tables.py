"""CL-853: one line with one word for every table the write journal does not govern yet.

`write-table-words.txt` holds `table | word | detail`, for exactly the tables of `PENDING`:

- `proven`: the write journal still has to govern it, and then it leaves both lists. Until then
  `who-decides.txt` says in one sentence who decides about it while the project roles are on.
- `not-by-an-agent`: no road an agent can take writes it. The detail says who does: `person`,
  `server`, `host` or `migration`, a colon and what. `write_reach.py` must find no road, also not
  through a trigger, a cascade, a plugin, or a request that a terminal sends for the owner.
- `old-check`: the guard of today keeps deciding, and the switch may not make it looser. The detail
  names the actions of the permission catalogue that write it, or the reason that catalogue gives
  for a route without an action. `server (no action of its own)`: the server writes it, and the
  catalogue has no action for that write.

The list only shrinks: `check_baseline_growth.py` refuses every added or changed line that the
coordinator did not name literally.

A table without a line, a line without a table, and a call that cannot be followed are red. The
tests watch the same tables while agents make requests (`tests/agent_table_recorder.py`).
It reads the text of the code and does not replace a review.
"""

from __future__ import annotations

import ast
import inspect
import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import write_reach
import write_scan as ws
from files_in import files_in

HERE = Path(__file__).resolve().parent
WORDS = HERE / "write-table-words.txt"
ROUTES = HERE.parent / "docs" / "route-access.txt"
# Whoever sets these going, the server runs them: a road that passes here is open, also when it
# starts at the watchdog. Each must exist. What a plugin imports is added (`plugin_doors`).
OTHERS = {
    "plugins/context.py::": "a plugin",
    "domain/automation_run.py::": "an automation",
    "domain/scheduled_tasks.py::tick": "a scheduled task",
}
PLUGINS = HERE.parent / "plugins"
WRITERS = ("person", "server", "host", "migration")
UNCHECKED = "server (no action of its own)"

# The places no reading can follow, each with why it is no road to a table.
BLIND: dict[str, str] = {
    "api/declare.py::router_files imports a computed name": "every router file, all scanned",
    "api/main.py::load_routers imports a computed name": "every router file, all scanned",
    "links/registry.py::Registry.__init__ imports a computed name": "links/plugins, all scanned",
    **{
        f"api/routers/{place} the module bind as a value": "the function `bind` of uploads/bind.py"
        for place in (
            "comments.py::create_comment.<locals>.bind_attachments",
            "comments.py::patch_comment.<locals>.bind_attachments",
            "milestone_members.py::create_held_ticket.<locals>.bind_attachments",
            "quick_ask.py::quick_ask.<locals>.bind_attachments",
            "tickets.py::create_ticket.<locals>.add_links_and_attachments",
            "tickets.py::patch_ticket.<locals>.bind_attachments",
        )
    },
    "domain/export.py::_as_read the module rules as a value": "a local list named `rules`",
}
_PERSON = (
    "require_human",
    "require_admin",
    "require_owner_session",
    "owner_session",
    "owner",
)
_CLOSED = re.compile(r"\.(?:" + "|".join(_PERSON) + r"|require_host)(?:_with_origin)?(?=,|$)")

Road = tuple[str, str]


def parse(lines: list[str]) -> tuple[dict[str, tuple[str, str]], list[str]]:
    words: dict[str, tuple[str, str]] = {}
    problems = []
    for line in lines:
        table, word, detail = ([p.strip() for p in line.split(" | ")] + ["", ""])[:3]
        if line.count(" | ") != 2 or word not in (
            "proven",
            "not-by-an-agent",
            "old-check",
        ):
            problems.append(f"{table}: not `table | word | detail`")
        elif table in words:
            problems.append(f"{table}: two lines")
        elif not detail:
            problems.append(f"{table}: no detail")
        words[table] = (word, detail)
    return words, problems


def open_roads(text: str) -> tuple[set[Road], set[Road]]:
    """(every route, those an agent or a request on the owner's behalf may take), from the
    generated `docs/route-access.txt`. A route it does not judge counts as open."""
    rows: dict[Road, dict[str, str]] = defaultdict(dict)
    for line in text.splitlines():
        if line and not line.startswith("#"):
            method, path, kind, detail, _ = line.split("\t")
            rows[method, path][kind] = detail
    closed = set()
    for road, found in rows.items():
        if "terminal-login" in found:  # the owner's own login, but the terminal is an agent's
            continue
        judged = found.get("write-boundary")
        if judged is None:
            shut = _CLOSED.search(found.get("guard", "")) is not None
        else:
            shut = judged == "person-only" or "agents refused" in judged
        if shut:
            closed.add(road)
    return set(rows), set(rows) - closed


def endpoints() -> dict[str, set[Road]]:
    """function -> its routes, read from the router files themselves."""
    from crewhub_loops.api.declare import router_files

    out: dict[str, set[Road]] = defaultdict(set)
    for _, module in router_files():
        for route in module.router.routes:
            run = inspect.unwrap(route.endpoint)
            file = run.__module__.removeprefix("crewhub_loops.").replace(".", "/")
            out[f"{file}.py::{run.__qualname__}"] |= {(m, route.path) for m in route.methods}
    return out


def plugin_doors(folder: Path) -> dict[str, str]:
    """What the plugins of this repository import from the package: a road for a plugin. It reads
    `from crewhub_loops... import name`; any other import of the package counts for everything."""
    out = {}
    for file in files_in(folder, "*/**/*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            text = ast.unparse(node) if isinstance(node, ast.Import | ast.ImportFrom) else ""
            if text.startswith(("import crewhub_loops", "from crewhub_loops import")) or (
                text.startswith("from crewhub_loops") and text.endswith("import *")
            ):
                out[""] = f"a plugin ({file.name}: `{text}` cannot be followed)"
            if isinstance(node, ast.Name | ast.Attribute | ast.alias):
                name = getattr(node, "id", "") or getattr(node, "attr", "")
                name = name or getattr(node, "name", "")
                if name.rpartition(".")[2] in ("import_module", "__import__", "importlib"):
                    out[""] = f"a plugin ({file.name}: imports by a text)"
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("crewhub_loops"):
                module = (node.module or "").removeprefix("crewhub_loops").strip(".")
                path = module.replace(".", "/")
                for name in node.names:
                    out[f"{path}.py::{name.name}"] = "a plugin"
                    out[f"{path}/{name.name}.py::".lstrip("/")] = "a plugin"
    return out


_REMOVES = re.compile(
    r"\b(?:DELETE\s+FROM|(?:INSERT\s+OR\s+)?REPLACE\s+INTO|UPDATE\s+OR\s+REPLACE)\s+"
    r"(?:[\"`\[]?\w+[\"`\]]?\s*\.\s*)?[\"`\[]?(\w*)",
    re.IGNORECASE,
)
_CHANGES = re.compile(r"\b(?:UPDATE|INSERT\s+INTO)\s+$", re.IGNORECASE)
Step = tuple[str, str]  # ("write" or "delete", table)


def _removed(text: str) -> set[str]:
    """The tables a text deletes rows of; REPLACE deletes the row it replaces. "?": a hole."""
    return {found[1].lower() or "?" for found in _REMOVES.finditer(text)}


def _causes(conn: sqlite3.Connection) -> dict[Step, set[Step]]:
    """What a write or a delete of a table also does, one step on: triggers, cascades."""
    out: dict[Step, set[Step]] = defaultdict(set)
    for kind, name, table, sql in conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
    ).fetchall():
        if kind == "trigger":
            on = str(table).lower()
            out["write", on] |= {("write", t) for _, t in ws.write_targets(sql or "")}
            out["write", on] |= {("delete", t) for t in _removed(sql or "")}
        elif kind == "table":
            child = str(name).lower()
            out["delete", child].add(("write", child))
            for row in conn.execute(f'PRAGMA foreign_key_list("{name}")').fetchall():
                parent = str(row[2]).lower()
                if row[6] not in ("NO ACTION", "RESTRICT"):
                    out["delete", parent].add(("delete" if row[6] == "CASCADE" else "write", child))
                if row[5] not in ("NO ACTION", "RESTRICT"):
                    out["write", parent].add(("write", child))
    return out


def _indirect(conn: sqlite3.Connection, tables: set[str]) -> dict[str, set[Step]]:
    """table -> every write or delete that also writes it, however many steps away."""
    before: dict[Step, set[Step]] = defaultdict(set)
    for cause, effects in _causes(conn).items():
        for effect in effects:
            before[effect].add(cause)
    out = {}
    for table in tables:
        seen = {("write", table)}
        todo = list(seen)
        while todo:
            for cause in before[todo.pop()] - seen:
                seen.add(cause)
                todo.append(cause)
        out[table] = seen
    return out


def _writers(scanner: ws.Scanner, causes: set[Step]) -> set[str]:
    writes = {t for kind, t in causes if kind == "write"}
    deletes = {t for kind, t in causes if kind == "delete"} - writes
    out = set()
    for ident, fn in scanner.funcs.items():
        if fn.writes & writes:
            out.add(ident)
        elif deletes:
            texts = [
                n.value
                for r in fn.nodes
                for n in ws.own(r)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ]
            removed = set().union(*(_removed(t) for t in texts))
            named = {t for text in texts for _, t in ws.write_targets(text)}
            unread = fn.writes - named  # its text stands elsewhere: it may be a delete
            if any(_CHANGES.search(t) for t in texts):  # `f"UPDATE {table} ..."`
                unread = set()
            if deletes & (removed | unread) or ("?" in removed and fn.writes & deletes):
                out.add(ident)
    return out


# Every road that writes the lane of an agent and asks no role: its own rule decides. A family
# (`identity_and_host`) covers a new road without a word; this list does not. A new road: read
# what its own rule asks first, then add it here.
BY_OWN_RULE = {
    "agent_lanes": {
        "DELETE /api/agents/{name}",
        "PATCH /api/agents/{name}",
        "POST /api/agents/cutover/approve",
        "POST /api/agents/export",
        "POST /api/agents/export/diff",
        "POST /api/desktop/lead",
        "POST /api/hosts/{host_id}/lead-starts/{request_id}/answer",
        "POST /api/leads",
        "POST /api/owner-requests",
        "POST /api/owner-requests/{request_id}/execute",
        "POST /api/owner-requests/{request_id}/pane",
        "PUT /api/agents/{name}/lane",
        "PUT /api/agents/{name}/lane/account",
        "PUT /api/agents/{name}/lane/model",
        "PUT /api/agents/{name}/lane/permission-mode",
        "PUT /api/agents/{name}/lane/program-dir",
        "PUT /api/lane-watch/observations",
    }
}


def check(
    conn: sqlite3.Connection,
    scanner: ws.Scanner,
    pending: frozenset[str],
    lines: list[str],
    roads: tuple[set[Road], set[Road]],
    ends: dict[str, set[Road]],
    blind: dict[str, str],
    others: dict[str, str],
    exceptions: dict[str, tuple[str, tuple[str, ...], str]] | None = None,
    by_own_rule: dict[str, set[str]] | None = None,
) -> list[str]:
    from crewhub_loops.auth import permission_catalogue as catalogue

    words, problems = parse(lines)
    problems += [f"table {t} has no line and no word" for t in sorted(pending - set(words))]
    problems += [f"{t}: a line, but it is not pending" for t in sorted(set(words) - pending)]
    known, opened = roads
    problems += [
        f"{ident}: {m} {p} is not in docs/route-access.txt"
        for ident, found in sorted(ends.items())
        for m, p in sorted(found - known)
        if m != "HEAD"
    ]
    problems += [
        f"{name}: ON CONFLICT REPLACE in the schema: an insert also deletes rows, unseen"
        for name, sql in conn.execute("SELECT name, sql FROM sqlite_master").fetchall()
        if re.search(r"ON\s+CONFLICT\s+REPLACE", sql or "", re.IGNORECASE)
    ]
    reach = write_reach.Reach(scanner, exceptions)
    seen_blind = Counter(re.sub(r":\d+ ", " ", x) for x in reach.blind())
    problems += [
        f"cannot be followed: {x}" + (f" ({n} times)" if n > 1 else "")
        for x, n in sorted(seen_blind.items())
        if x not in blind or n > 1
    ]
    problems += [f"stale: {x}" for x in sorted(set(blind) - set(seen_blind))]
    problems += [
        f"{x} does not exist (another name? give the list its new name)"
        for x in [*write_reach.STARTS, *OTHERS]
        if not any(ident.startswith(x) for ident in scanner.funcs)
    ]
    problems += [f"a start of the server: {x}" for x in reach.started_elsewhere()]
    names = {a.id for a in catalogue.ACTIONS} | set(catalogue.EXEMPT.values()) | {UNCHECKED}
    indirect = _indirect(conn, set(pending))
    for table, (word, detail) in sorted(words.items()):
        if table not in pending or word == "proven":
            continue
        given = {x.strip() for x in detail.split(",")} if word == "old-check" else set()
        if given - names:
            problems.append(f"{table}: unknown action {', '.join(sorted(given - names))}")
        if UNCHECKED in given:
            continue
        up = reach.up(sorted(_writers(scanner, indirect[table])))
        for ident in sorted(set(up) - set(write_reach.STARTS)):
            called = reach.callers(ident) or ident in reach.at_start
            if not called and ident not in ends:
                problems.append(f"{table}: nothing is seen to call {write_reach.road(up, ident)}")
            for lost in sorted(reach.lost.get(ident, ())):
                problems.append(f"{table}: cannot be followed: {ident} in {lost}")
        if by_own_rule and table in by_own_rule:
            found = {
                road for ident in up for road in ends.get(ident, ()) if road in catalogue.EXEMPT
            }
            seen, listed = {f"{m} {p}" for m, p in found}, by_own_rule[table]
            problems += [
                f"{table}: {x} writes it by its own rule, and is not listed"
                for x in sorted(seen - listed)
            ]
            problems += [f"stale: {table}: {x} by its own rule" for x in sorted(listed - seen)]
        taken = {ident: ends[ident] & opened for ident in up if ends.get(ident, set()) & opened}
        if word == "old-check":
            for ident, found in sorted(taken.items()):
                for m, p in sorted(found):
                    does = set(catalogue.actions_for(m, p) or ())
                    does = does or {catalogue.EXEMPT.get((m, p), UNCHECKED)}
                    if not does & given:
                        road = write_reach.road(up, ident)
                        problems.append(f"{table}: {m} {p} writes it as {sorted(does)}: {road}")
            continue
        who = detail.partition(":")[0]
        if who not in WRITERS:
            problems.append(f"{table}: the detail starts with one of {', '.join(WRITERS)}")
        if (who == "migration") != (not up):
            problems.append(f"{table}: `{who}`, but {len(up)} function(s) lead to a write")
        for ident, found in sorted(taken.items()):
            method, path = min(found)
            road = write_reach.road(up, ident)
            problems.append(f"{table}: an agent can write it by {method} {path}: {road}")
        for ident in sorted(up):
            for place, what in others.items():
                if ident.startswith(place):
                    problems.append(f"{table}: {what} can write it: {write_reach.road(up, ident)}")
    return problems + [f"stale: {x}" for x in reach.stale()]


# -- the planted misses ---------------------------------------------------------------------------


def bites() -> list[str]:
    """One small package, and one miss at a time."""
    import write_roads
    from crewhub_loops.auth import permission_catalogue as catalogue

    action = catalogue.ACTIONS[0].id
    domain = "def save(tx): tx.execute('DELETE FROM notes')\ndef read(tx): ...\n"
    route = "from crewhub_loops.domain import notes\ndef put(tx): notes.save(tx)\n"
    stubs = {
        "api/main": "def create_app():\n    def lifespan(app): ...\n    keep = lifespan\n",
        "watchdog/runner": "class Watchdog:\n    def _run(self): ...\n",
        "plugins/loader": "class PluginLifecycle:\n    def open(self): ...\n",
        "plugins/context": "def nothing(): ...\n",
        "domain/automation_run": "def nothing(): ...\n",
        "domain/scheduled_tasks": "def tick(): ...\n",
    }
    schema = "CREATE TABLE notes (id); CREATE TABLE other (id);"
    put = ("PUT", "/api/notes")
    api = "api/routers/more"
    use = "from crewhub_loops.domain import notes\n"
    by_go = f"notes: an agent can write it by PUT /api/other: {api}.py::go"
    chain = (
        "CREATE TABLE other (id INTEGER PRIMARY KEY);"
        "CREATE TABLE middle (id INTEGER PRIMARY KEY,"
        " up REFERENCES other(id) ON DELETE CASCADE);"
        "CREATE TABLE notes (id, up REFERENCES middle(id) ON DELETE CASCADE);"
    )
    one = (
        "CREATE TABLE other (id INTEGER PRIMARY KEY);"
        "CREATE TABLE notes (id, up REFERENCES other(id) ON DELETE CASCADE);"
    )
    line = "notes | not-by-an-agent | person: x"
    other = "def other(tx): tx.execute('INSERT INTO other VALUES (1)')\n"

    def run(
        *lines: str,
        shut: bool = True,
        more: dict[str, str] | None = None,
        sql: str = "",
        pending: str = "notes",
        opened: str = "",
        tables: str = schema,
        without: str = "",
        blind: dict[str, str] | None = None,
        others: dict[str, str] | None = None,
        known: dict[str, tuple[str, tuple[str, ...], str]] | None = None,
        unknown: str = "",
        by_own_rule: set[str] | None = None,
    ) -> list[str]:
        modules = stubs | {"domain/notes": domain, "api/routers/notes": route} | (more or {})
        modules.pop(without, None)
        scanner, _ = write_roads.fixture_scan(modules)
        conn = sqlite3.connect(":memory:")
        conn.executescript(tables + sql)
        ends = {"api/routers/notes.py::put": {put}}
        free = set() if shut else {put}
        if opened:
            ends[opened] = {("PUT", "/api/other")}
            free.add(("PUT", "/api/other"))
        own = ("POST", "/api/leads")  # a road that asks no role
        if by_own_rule is not None:
            ends["api/routers/notes.py::put"].add(own)
        every = {put, own, ("PUT", "/api/other")}
        found = check(
            conn,
            scanner,
            frozenset(pending.split()),
            list(lines or [line]),
            (every - {("PUT", unknown)}, free),
            ends,
            blind or {},
            OTHERS | (others or {}),
            known,
            {"notes": by_own_rule or set()},
        )
        conn.close()
        return found

    def go(text: str, **kw: Any) -> list[str]:
        """One more router, whose `go` is an open route."""
        return run(more={api: use + text}, opened=f"{api}.py::go", **kw)

    def plugin(text: str) -> list[str]:
        """The file of a plugin, and the closed route of `run`."""
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "mine" / "plugin.py"
            file.parent.mkdir()
            file.write_text(text, encoding="utf-8")
            return run(others=plugin_doors(Path(folder)))

    unique = one.replace("PRIMARY KEY)", "PRIMARY KEY, n UNIQUE)")
    dep = use + "def dep(tx): notes.save(tx)\nNoteDep = Annotated[int, Depends(dep)]\n"
    get_dep = "from crewhub_loops.api.deps import NoteDep\n"
    table = "JOBS = {'x': of(notes.save)}\ndef go(tx): JOBS['x'](tx)\n"
    place = f"{api}.py handed to of"
    box = "class Box:\n    def __exit__(self, *a): notes.save(self)\n"
    whole = "from crewhub_loops import domain\n"
    module = "crewhub_loops.domain.notes"

    def unread(name: str, text: str, why: str) -> dict[str, tuple[list[str], str]]:
        return {name: (go(f"def go(tx): {text}\n"), f"{api}.py::go {why}")}

    cases: dict[str, tuple[list[str], str]] = {
        "a clean table": (run(), ""),
        "a table without a line": (run(pending="notes new"), "table new has no line"),
        "a line without a table": (run(line, "gone | proven | x"), "gone: a line, but"),
        "a line without a detail": (run("notes | proven | "), "no detail"),
        "an unknown word": (run("notes | fine | x"), "not `table | word"),
        "an open route": (run(shut=False), "an agent can write it by PUT /api/notes"),
        "an open route, behind a function handed on": (
            run(
                more={api: use + "def go(tx, run): run_sync(notes.save, tx)\n"},
                opened=f"{api}.py::go",
            ),
            "an agent can write it by PUT /api/other",
        ),
        "an open route, behind a stored function": (
            run(
                more={api: use + "JOBS = {'x': notes.save}\ndef go(tx): JOBS['x'](tx)\n"},
                opened=f"{api}.py::go",
            ),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:2 used in Assign",
        ),
        "an open route, behind a trigger": (
            run(
                more={api: other},
                sql="CREATE TRIGGER t AFTER INSERT ON other BEGIN DELETE FROM notes; END;",
                pending="notes other",
                opened=f"{api}.py::other",
            ),
            "notes: an agent can write it by PUT /api/other",
        ),
        "a method of the plugin API": (
            run(more={"plugins/context": use + "def tidy(tx): notes.save(tx)\n"}),
            "a plugin can write it",
        ),
        "a step of an automation": (
            run(more={"domain/automation_run": use + "def step(tx): notes.save(tx)\n"}),
            "an automation can write it",
        ),
        "a function handed to something unknown": (
            run(more={api: use + "def go(tx, box): box.keep(notes.save)\n"}),
            "cannot be followed: domain/notes.py::save",
        ),
        "a module used as a value": (
            run(more={api: use + "def go(tx, box): box(notes)\n"}),
            "cannot be followed: api/routers/more.py::go the module notes",
        ),
        "a function by a computed name": (
            run(more={api: use + "def go(tx, n): getattr(notes, n)(tx)\n"}),
            "calls getattr(..., a computed name)",
        ),
        "a factory whose result is stored": (
            go(
                "def of(put):\n    def adapter(tx): put(tx)\n    return adapter\n"
                "JOBS = {'x': of(notes.save)}\ndef go(tx): JOBS['x'](tx)\n"
            ),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:5 handed to of",
        ),
        "a register of the package itself": (
            go(
                "JOBS = []\ndef register(fn): JOBS.append(fn)\nregister(notes.save)\n"
                "def go(tx):\n    for job in JOBS: job(tx)\n"
            ),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:4 handed to register",
        ),
        "a decorator that registers": (
            go(
                "JOBS = {}\ndef on(name):\n    def keep(fn):\n        JOBS[name] = fn\n"
                "        return fn\n    return keep\n"
                "@on('x')\ndef step(tx): notes.save(tx)\ndef go(tx): JOBS['x'](tx)\n"
            ),
            f"cannot be followed: {api}.py::step in {api}.py:8 decorated by on",
        ),
        "a loop that fills a list": (
            go(
                "JOBS = []\nfor job in {'x': notes.save}.values(): JOBS.append(job)\n"
                "def go(tx): JOBS[0](tx)\n"
            ),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:3 used in Attribute",
        ),
        "a module that passes it on under another name": (
            run(
                more={
                    "domain/more": "from crewhub_loops.domain.notes import save as keep\n",
                    api: "from crewhub_loops.domain.more import keep as k\ndef go(tx): k(tx)\n",
                },
                opened=f"{api}.py::go",
            ),
            by_go,
        ),
        "a module imported by its text": (
            go("def go(tx): import_module('crewhub_loops.domain.notes').save(tx)\n"),
            f"cannot be followed: {api}.py::go imports by a text",
        ),
        "a decorator from elsewhere": (
            go("@bus.listen\ndef step(tx): notes.save(tx)\ndef go(tx): ...\n"),
            f"cannot be followed: {api}.py::step in {api}.py:2 decorated by listen",
        ),
        "a dependency in an annotation": (
            go("def dep(tx): notes.save(tx)\ndef go(x: Annotated[int, Depends(dep)]): return x\n"),
            by_go,
        ),
        "a dependency as a default": (
            go("def dep(tx): notes.save(tx)\ndef go(x=Depends(dep)): return x\n"),
            by_go,
        ),
        "a dependency of a route's decorator": (
            go(
                "def dep(tx): notes.save(tx)\n"
                "@router.put('/x', dependencies=[Depends(dep)])\ndef go(): ...\n"
            ),
            by_go,
        ),
        "a dependency of a whole router": (
            go(
                "def dep(tx): notes.save(tx)\nrouter = APIRouter(dependencies=[Depends(dep)])\n"
                "@router.put('/x')\ndef go(): ...\n"
            ),
            f"cannot be followed: {api}.py::dep in {api}.py:3 Depends in a place",
        ),
        "a write at the end of a `with`": (
            go(
                "class Box:\n    def __enter__(self): return self\n"
                "    def __exit__(self, *a): notes.save(self.tx)\n"
                "def go(tx):\n    with Box(): pass\n"
            ),
            by_go,
        ),
        "an object that is called": (
            go(
                "class Box:\n    def __call__(self, tx): notes.save(tx)\n"
                "box = Box()\ndef go(tx): box(tx)\n"
            ),
            f"nothing is seen to call {api}.py::Box.__call__",
        ),
        "a cascade": (go("def go(tx): tx.execute('DELETE FROM other')\n", tables=one), by_go),
        "an update is no cascade": (
            [
                x
                for x in go("def go(tx): tx.execute('UPDATE other SET id = 1')\n", tables=one)
                if by_go in x
            ],
            "",
        ),
        "two cascades": (
            go("def go(tx): tx.execute('DELETE FROM other')\n", tables=chain),
            by_go,
        ),
        "a REPLACE of the parent": (
            go("def go(tx): tx.execute('INSERT OR REPLACE INTO other VALUES (1)')\n", tables=one),
            by_go,
        ),
        "a trigger that deletes the parent": (
            go(
                "def go(tx): tx.execute('INSERT INTO far VALUES (1)')\n",
                tables=one,
                sql="CREATE TABLE far (id); CREATE TRIGGER t AFTER INSERT ON far"
                " BEGIN DELETE FROM other; END;",
            ),
            by_go,
        ),
        "the plugin API under another name": (
            run(without="plugins/context"),
            "plugins/context.py:: does not exist",
        ),
        "a start of the server under another name": (
            run(without="watchdog/runner"),
            "watchdog/runner.py::Watchdog._run does not exist",
        ),
        "a request that starts what only the server starts": (
            go("def go(app, lifecycle): lifecycle.open(app)\n"),
            f"a start of the server: plugins/loader.py::PluginLifecycle.open is called by {api}",
        ),
        "a scheduled task": (
            run(more={"domain/scheduled_tasks": use + "def tick(tx): notes.save(tx)\n"}),
            "notes: a scheduled task can write it: domain/scheduled_tasks.py::tick",
        ),
        "a road that ends where nobody calls": (
            run(more={api: use + "def go(tx): notes.save(tx)\n"}),
            f"notes: nothing is seen to call {api}.py::go",
        ),
        "a stored function that a person looked at": (
            go(table, known={place: ("JOBS", (f"{api}.py::go",), "x")}),
            by_go,
        ),
        "another reader of its table": (
            go(
                table + "def more(tx): JOBS['x'](tx)\n",
                known={place: ("JOBS", (f"{api}.py::go",), "x")},
            ),
            f"stale: {place}: {api}.py::more reads JOBS",
        ),
        "a reader of its table that is gone": (
            go(table, known={place: ("JOBS", (f"{api}.py::go", f"{api}.py::old"), "x")}),
            f"stale: {place}: {api}.py::old does not read JOBS",
        ),
        "a reader that knows its table under another name": (
            run(
                more={
                    api: use + table,
                    "domain/more": "from crewhub_loops.api.routers.more import JOBS as J\n"
                    "def more(tx): J['x'](tx)\n",
                },
                known={place: ("JOBS", (f"{api}.py::go",), "x")},
            ),
            f"stale: {place}: domain/more.py::more reads JOBS",
        ),
        "a function kept in another table than its line names": (
            go(table, known={place: ("MORE", (), "x")}),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:2 handed to of",
        ),
        "a line about a place that is gone": (
            run(known={place: ("", (), "x")}),
            f"stale: {place}: not needed any more",
        ),
        "a plugin that imports": (
            plugin(f"from {module} import save\n"),
            "notes: a plugin can write it",
        ),
        "a plugin that imports a module under another name": (
            plugin(f"import {module} as n\ndef f(tx): n.save(tx)\n"),
            "cannot be followed) can write it",
        ),
        "a plugin that imports by a text": (
            plugin(f"import importlib\ndef f(tx): importlib.import_module('{module}').save(tx)\n"),
            "imports by a text) can write it",
        ),
        "a dependency with its name between quotes, that a closed route has too": (
            run(
                more={
                    "api/deps": dep,
                    api: get_dep + "def go(x: 'NoteDep'): return x\n",
                    "api/routers/notes": use
                    + get_dep
                    + "def put(tx, x: NoteDep): notes.save(tx)\n",
                },
                opened=f"{api}.py::go",
            ),
            f"cannot be followed: api/deps.py::dep in {api}.py::go has NoteDep as a text",
        ),
        "an UPDATE OR REPLACE of the parent": (
            go("def go(tx): tx.execute('UPDATE OR REPLACE other SET n = 1')\n", tables=unique),
            by_go,
        ),
        "a table that replaces by itself": (
            run(tables=unique.replace("UNIQUE", "UNIQUE ON CONFLICT REPLACE")),
            "other: ON CONFLICT REPLACE in the schema",
        ),
        "a hook of an object from a library, next to a closed caller": (
            go("def go(server): server.on_message = notes.save\n"),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:2 used in Assign",
        ),
        "a function kept in passing": (
            go("if (job := notes.save): ...\ndef go(tx): job(tx)\n"),
            "cannot be followed: domain/notes.py::save in api/routers/more.py:2 used in NamedExpr",
        ),
        "a class as a dependency, next to a closed caller": (
            go(
                "class Box:\n    def __init__(self, tx): notes.save(tx)\n"
                "def go(x=Depends(Box)): return x\n"
            ),
            by_go,
        ),
        "a class with another name": (
            go(box + "Keep = Box\ndef go(tx):\n    with Keep(): ...\n"),
            f"{api}.py::Box.__exit__ in {api}.py:4 kept for later",
        ),
        "an object that the start puts in the state": (
            go(box + "def start(app): x = app.box = Box()\ndef go(app):\n    with app.box: ...\n"),
            f"{api}.py::Box.__exit__ in {api}.py:4 kept for later",
        ),
        "an object that a function keeps for the whole module": (
            go(
                box + "def start():\n    global BOX\n    BOX = Box()\n"
                "def go(tx):\n    with BOX: ...\n"
            ),
            f"{api}.py::Box.__exit__ in {api}.py:6 kept for later",
        ),
        "another name for a dependency": (
            run(
                more={
                    "api/deps": dep + "type More = NoteDep\n",
                    api: "from crewhub_loops.api import deps\ndef go(x: deps.More): return x\n",
                },
                opened=f"{api}.py::go",
            ),
            "api/deps.py::dep in api/deps.py:4 kept for later",
        ),
        "a dependency given to a router by a function": (
            go(
                "def dep(tx): notes.save(tx)\n"
                "def go(app): app.include_router(r, dependencies=[Depends(dep)])\n"
            ),
            f"{api}.py::dep in {api}.py:3 Depends in a place that is not a route",
        ),
        "a whole annotation between quotes": (
            go("def dep(tx): notes.save(tx)\ndef go(x: 'Annotated[int, Depends(dep)]'): ...\n"),
            f"{api}.py::go has a Depends in a text",
        ),
        "one name with two imports": (
            go(
                f"try:\n    from {module} import save as s\n"
                "except ImportError:\n    from other import save as s\ndef go(tx): s(tx)\n"
            ),
            f"{api}.py::<module> has two imports of the name s",
        ),
        "two classes that a third one joins": (
            go(
                "class Put:\n    def store(self, tx): notes.save(tx)\n"
                "class Act:\n    def act(self, tx): self.store(tx)\n"
                "class Both(Put, Act): ...\ndef go(tx): Both().act(tx)\n"
            ),
            by_go,
        ),
        "an object made at import, with a method that the language runs": (
            go(
                "class Box:\n    def __add__(self, tx): notes.save(tx)\n"
                "box = Box()\ndef go(tx): return box + tx\n"
            ),
            f"cannot be followed: {api}.py::Box.__add__ in {api}.py:4 an object made at import",
        ),
        **unread("attrgetter", "attrgetter('save')(tx.notes)(tx)", "uses attrgetter()"),
        **unread("sys.modules", f"sys.modules['{module}'].save(tx)", "reads sys.modules"),
        **unread("__dict__", "notes.__dict__['save'](tx)", "reads the names of the module notes"),
        **unread("vars()", "vars(notes)['save'](tx)", "uses vars()"),
        "a module behind its package": (go(whole + "def go(tx): domain.notes.save(tx)\n"), by_go),
        "a module by getattr of its package": (
            go(whole + "def go(tx): getattr(domain, 'notes').save(tx)\n"),
            by_go,
        ),
        "import *": (
            go(f"from {module} import *\ndef go(tx): save(tx)\n"),
            "imports everything",
        ),
        "an import without a name": (
            go(f"import {module}\ndef go(tx): {module}.save(tx)\n"),
            "imports a module without a name for it",
        ),
        "a table with two lines": (run(line, line), "notes: two lines"),
        "an unknown action": (
            run("notes | old-check | notes.fly", shut=False),
            "notes: unknown action notes.fly",
        ),
        "an old check under another action": (
            run(f"notes | old-check | {action}", shut=False),
            "notes: PUT /api/notes writes it as",
        ),
        "a detail that starts with a wrong word": (
            run("notes | not-by-an-agent | nobody: x"),
            "notes: the detail starts with one of",
        ),
        "a route that is not in the list of routes": (
            run(unknown="/api/notes"),
            "PUT /api/notes is not in docs/route-access.txt",
        ),
        "a new road by its own rule": (
            run(by_own_rule=set()),
            "notes: POST /api/leads writes it by its own rule, and is not listed",
        ),
        "a listed road by its own rule": (run(by_own_rule={"POST /api/leads"}), ""),
        "a listed road that is gone": (
            run(by_own_rule={"POST /api/leads", "POST /api/x"}),
            "stale: notes: POST /api/x by its own rule",
        ),
        "an exception that is not needed": (run(blind={"x": "y"}), "stale: x"),
        "a table nobody writes": (
            run("notes | not-by-an-agent | migration: x"),
            "function(s) lead",
        ),
    }
    # several of these also break the rule for `other`, which has no line: only the first counts
    fails = [
        f"table words, {name}: wanted {needle or 'no problem'!r}, got {found}"
        for name, (found, needle) in cases.items()
        if (not needle and found) or (needle and not any(needle in p for p in found))
    ]
    text = "PUT\t/a\twrite-boundary\tperson-only\tall\n"
    if open_roads(text)[1] or not open_roads(text + "PUT\t/a\tterminal-login\t-\tall\n")[1]:
        fails.append("table words: a request that a terminal sends for the owner is not a road")
    return fails
