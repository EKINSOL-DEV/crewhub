"""CL-320: the guard on writes of a ticket's description or title (CL-319, the review's P2 and P3).

Nothing may overwrite `tickets.title`, `tickets.body_json` or `tickets.body_text` without keeping the previous text. The
guard counts STATEMENTS per file and function (an allowlist of exact places, a reason each), not file names, so a second
overwrite added next to a listed one fails. It reads the source with `ast` (adjacent and concatenated literals, f-strings,
docstrings left out) and reads each SQL statement after normalising it (case, quotes, aliases, `OR REPLACE`, `REPLACE INTO`,
an upsert's `DO UPDATE SET`), and it scans `services/api/src`, `scripts/`, `plugins/` and every `.sql` file there.
Test only: no product behaviour changes."""

import ast
import re
from collections import Counter
from pathlib import Path

from repo_files import files_in

COLUMNS = {"body_json", "body_text", "title"}
REPO = Path(__file__).resolve().parents[3]
SCANNED = ("services/api/src", "scripts", "plugins")
EXECUTES = {"execute", "executemany", "executescript"}
# it runs the UPDATE of whoever calls it: a caller's own `x["title"] = ...` counts
STORES = {"_store_patch"}

# kind: `insert` a creation (nothing to keep) | `update` a constant UPDATE of one of the columns | `update_dynamic` an UPDATE whose
# SET list is built at run time | `upsert` an INSERT ... DO UPDATE SET of one of them | `dict` a `x["title"] = ...` style write in a
# function that runs SQL (the dynamic UPDATE's own assignments). A new place must be added HERE with its reason, and keep the
# previous text through `body_revisions`, or the test fails.
ALLOWED: dict[tuple[str, str], tuple[dict[str, int], str]] = {
    ("services/api/src/crewhub_loops/domain/body_revisions.py", "replace_body"): (
        {"update": 1}, "the ONE overwrite helper: keeps the previous text and leaves the history line"),
    ("services/api/src/crewhub_loops/domain/tickets.py", "update_ticket"): (
        {"dict": 2}, "the text of a PATCH, written by `_store_patch`: keeps the previous text through body_revisions.keep"),
    ("services/api/src/crewhub_loops/domain/tickets.py", "_store_patch"): (
        {"update_dynamic": 1}, "the dynamic UPDATE of a PATCH, for `update_ticket` alone"),
    ("services/api/src/crewhub_loops/domain/release_actions.py", "_sync_carrier"): (
        {"update": 1}, "the carrier TITLE follows the release by the release's own rule (a history line with the actor)"),
    ("services/api/src/crewhub_loops/domain/tickets.py", "create_ticket_in_tx"): (
        {"insert": 1}, "every API creation path funnels here"),
    ("services/api/src/crewhub_loops/domain/ticket_write.py", "change_ticket"): (
        {"update_dynamic": 1}, "the ONE version-bumping UPDATE: its SET list is the caller's constants (park.py's parked_* today) and a text column is refused in the function"),
}  # fmt: skip

_QUOTES = r"""[\s"'`\[\]]*"""  # what may sit between two words of one statement: spaces and the quotes of adjacent literals
_UPDATE_AT = re.compile(
    r"(?is)update"
    + _QUOTES
    + r"(?:or\s+\w+"
    + _QUOTES
    + r")?(?:main\."
    + _QUOTES
    + r")?tickets\b(?:\s+(?:as\s+)?\w+)?"
    + _QUOTES
    + r"set\b"
    + _QUOTES
    + r"(?:[^;{]{0,500}?\b(?:body_json|body_text|title)\b\s*=|(?:[\w.,\s\"'`=?()+-]{0,200}?,"
    + _QUOTES
    + r")?\{)"
)
_INSERT_AT = re.compile(
    r"(?is)(?:insert|replace)"
    + _QUOTES
    + r"(?:or\s+\w+"
    + _QUOTES
    + r")?(?:into"
    + _QUOTES
    + r")?(?:main\."
    + _QUOTES
    + r")?tickets\b"
)
_KEY_AT = re.compile(r"""\[\s*["'](?:body_json|body_text|title)["']\s*\]\s*=""")


def worth_parsing(text: str) -> bool:
    """The cheap look before any `ast` parse (CL-320, the 50 ms rule): only a file whose text has an UPDATE that sets one of the columns (or a built SET list), an INSERT or a REPLACE
    on the tickets table, or that stores one of the columns under a dict key beside a `.execute`, is parsed. The detailed patterns run only where one of the three words stands within
    60 characters before `tickets` (plain string search first: a regex over every file costs more than the budget)."""
    low = text.lower()
    at = low.find("tickets")
    if at < 0:
        return False
    while at >= 0:
        start = max(0, at - 60)
        near = low[start:at]
        for word in ("update", "insert", "replace"):
            found = near.rfind(word)
            if found < 0:
                continue
            if word == "update":
                if _UPDATE_AT.match(text, start + found, at + 700):
                    return True
            elif _INSERT_AT.match(text, start + found, at + 10):
                return True
        at = low.find("tickets", at + 7)
    return bool(_KEY_AT.search(text)) and ".execute" in text


_UPDATE = re.compile(
    r"\bupdate (?:or \w+ )?(?:main\.)?(?:tickets|\{\})(?: as \w+| (?!set\b)\w+)? set (?P<rest>.*)"
)
_INSERT = re.compile(r"\b(?:insert (?:or \w+ )?into|replace into) (?:main\.)?(?:tickets|\{\})\b")


def _normalised(sql: str) -> str:
    sql = sql.lower()
    for quote in '"`[]':
        sql = sql.replace(quote, "")
    return re.sub(r"\s+", " ", sql).strip()


def _top_level(text: str, stops: tuple[str, ...]) -> str:
    """`text` up to the first stop word outside parentheses (the end of a SET list)."""
    depth, out = 0, []
    for i, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if depth == 0 and char == " " and any(text.startswith(f" {w} ", i) for w in stops):
            break
        out.append(char)
    return "".join(out)


def _commas(text: str) -> list[str]:
    depth, parts, cur = 0, [], []
    for char in text:
        depth += (char == "(") - (char == ")")
        if char == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(char)
    parts.append("".join(cur))
    return parts


def statements(sql: str) -> list[str]:
    """The kinds of the statements in one piece of SQL text that write one of the three columns (or create a ticket)."""
    kinds: list[str] = []
    for statement in _normalised(sql).split(";"):
        statement = statement.strip()
        match = _UPDATE.search(statement)
        if match:
            clause = _top_level(
                match.group("rest") + " ", ("where", "from", "returning", "order", "limit")
            )
            for assignment in _commas(clause):
                target = assignment.split("=", 1)[0]
                if "{}" in target:
                    kinds.append(
                        "update_dynamic"
                    )  # the SET list is built at run time: it may name any column
                    break
                if set(re.findall(r"\w+", target)) & COLUMNS:
                    kinds.append("update")
                    break
        if _INSERT.search(statement):
            kinds.append("insert")
            if " do update set " in statement:
                after = statement.split(" do update set ", 1)[1]
                if any(
                    set(re.findall(r"\w+", a.split("=", 1)[0])) & COLUMNS for a in _commas(after)
                ):
                    kinds.append("upsert")
    return kinds


def _text_of(node: ast.AST) -> str | None:
    """A string literal, an f-string or a `+` of them as text (a part that is not a literal becomes `{}`)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text_of(node.left), _text_of(node.right)
        if left is not None or right is not None:
            return (left if left is not None else "{}") + (right if right is not None else "{}")
    return None


_TEXTUAL = (ast.Constant, ast.JoinedStr, ast.BinOp)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def python_writes(source: str) -> list[tuple[str, str]]:
    """(function, kind) for every write in one Python source, the function being the dotted def/class path. One flat pass over the tree: the text nodes and the dict stores are
    found first, and only those are placed in their def by line span (a walk that recurses with a scope list costs more than the whole budget)."""
    nodes = list(ast.walk(ast.parse(source)))
    defs = sorted(
        ((n.lineno, n.end_lineno or n.lineno, n) for n in nodes if isinstance(n, _DEFS)),
        key=lambda d: d[0],
    )
    skip: set[int] = set()  # the parts of a text already read as a whole, and docstrings

    def enclosing(line: int) -> list[ast.AST]:
        return [n for start, end, n in defs if start <= line <= end]

    def runs_sql(fn: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Call)
            and (
                (isinstance(n.func, ast.Attribute) and n.func.attr in EXECUTES)
                or (isinstance(n.func, ast.Name) and n.func.id in STORES)
            )
            for n in ast.walk(fn)
        )

    found: list[tuple[str, str]] = []
    for node in nodes:
        if id(node) in skip:
            continue
        kind_of = type(node)
        if kind_of is ast.Expr and _text_of(node.value) is not None:
            skip.update(
                id(n) for n in ast.walk(node)
            )  # a docstring or a bare string: not a statement that runs
        elif kind_of in _TEXTUAL:
            text = _text_of(node)
            if text is None:
                continue
            skip.update(id(n) for n in ast.walk(node))  # its parts are part of this text
            if "tickets" in text.lower() or "{" in text:
                path = (
                    ".".join(getattr(n, "name", "") for n in enclosing(node.lineno)) or "<module>"
                )
                found.extend((path, kind) for kind in statements(text))
        elif kind_of is ast.Subscript and isinstance(node.ctx, ast.Store):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in COLUMNS:
                scope = enclosing(node.lineno)
                fns = [n for n in scope if isinstance(n, _FUNCTIONS)]
                if fns and runs_sql(fns[-1]):
                    found.append((".".join(getattr(n, "name", "") for n in scope), "dict"))
    return found


def writes_in(rel: str, text: str) -> list[tuple[str, str]]:
    if rel.endswith(".sql"):
        return [("<sql>", kind) for kind in statements(text)]
    return python_writes(text) if worth_parsing(text) else []


def scan(root: Path, places: tuple[str, ...] = SCANNED) -> dict[tuple[str, str], dict[str, int]]:
    found: dict[tuple[str, str], Counter[str]] = {}
    for place in places:
        for path in sorted((root / place).rglob("*")):
            if path.suffix not in {".py", ".sql"} or not path.is_file():
                continue
            raw = path.read_bytes()
            if b"tickets" not in raw.lower():
                continue  # the cheapest look of all: no word `tickets`, nothing to decode
            rel = str(path.relative_to(root))
            if "/tests/" in rel or "/.venv/" in rel or "/node_modules/" in rel:
                continue
            for function, kind in writes_in(rel, raw.decode("utf-8")):
                found.setdefault((rel, function), Counter())[kind] += 1
    return {key: dict(counts) for key, counts in found.items()}


def test_every_statement_that_writes_a_ticket_text_is_listed_with_its_reason() -> None:
    # SLOW GUARD (the coordinator, CL-320): about 55 ms, over the 50 ms rule by his exception (at most 300 ms, this one test, the whole set under 30 s). A byte look at each file, a string
    # search near `tickets`, and only then `ast` on the five files that really write: the parse of those five is the floor.
    wanted = {place: counts for place, (counts, _reason) in ALLOWED.items()}
    assert all(files_in(REPO / place) for place in SCANNED)
    got = scan(REPO)
    assert got == wanted, {
        "new or more": {k: v for k, v in got.items() if wanted.get(k) != v},
        "gone or fewer": {k: v for k, v in wanted.items() if got.get(k) != v},
    }
    assert all(reason for _counts, reason in ALLOWED.values())


# One fixture per bypass shape the review named: each must be seen (a guard that misses one is no guard).
BYPASSES = {
    "lowercase": 'tx.execute("update tickets set title = ? where id = ?", v)',
    "adjacent literals": 'tx.execute("UPDATE tickets SET " "body_text = ? WHERE id = ?", v)',
    "adjacent literals over lines": 'tx.execute(\n    "UPDATE tickets SET "\n    "title = ? WHERE id = ?",\n    v,\n)',
    "concatenated literals": 'tx.execute("UPDATE tickets SET " + "body_json = ? WHERE id = ?", v)',
    "double-quoted names": 'tx.execute(\'UPDATE "tickets" SET "body_text" = ? WHERE id = ?\', v)',
    "backquoted names": "tx.execute('UPDATE `tickets` SET `title` = ?', v)",
    "bracketed names": "tx.execute('UPDATE [tickets] SET [title] = ?', v)",
    "OR REPLACE": 'tx.execute("UPDATE OR REPLACE tickets SET title = ? WHERE id = ?", v)',
    "OR IGNORE": 'tx.execute("UPDATE OR IGNORE tickets SET body_text = ?", v)',
    "REPLACE INTO": 'tx.execute("REPLACE INTO tickets (id, title) VALUES (?, ?)", v)',
    "INSERT OR REPLACE": 'tx.execute("INSERT OR REPLACE INTO tickets (id, title) VALUES (?, ?)", v)',
    "upsert": 'tx.execute("INSERT INTO tickets (id, title) VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET title = excluded.title", v)',
    "aliased target": 'tx.execute("UPDATE tickets AS t SET t.title = ? WHERE t.id = ?", v)',
    "aliased target without AS": 'tx.execute("UPDATE tickets t SET title = ? WHERE t.id = ?", v)',
    "aliased with a join": 'tx.execute("UPDATE tickets AS t SET title = o.title FROM other AS o WHERE o.id = t.id")',
    "a subquery value": 'tx.execute("UPDATE tickets SET body_text = (SELECT text FROM other WHERE id = ?) WHERE id = ?", v)',
    "a column after others": 'tx.execute("UPDATE tickets SET status = ?, version = version + 1, title = ? WHERE id = ?", v)',
    "a tuple assignment": 'tx.execute("UPDATE tickets SET (title, status) = (?, ?) WHERE id = ?", v)',
    "an f-string with the SET list built": 'tx.execute(f"UPDATE tickets SET {assignments} WHERE id = ?", v)',
    "an f-string with the table built": 'tx.execute(f"UPDATE {table} SET title = ? WHERE id = ?", v)',
    "executemany": 'tx.executemany("UPDATE tickets SET title = ? WHERE id = ?", rows)',
    "several statements in one string": "tx.executescript(\"UPDATE tickets SET status = 1; UPDATE tickets SET title = 'x';\")",
    "a dict named something else": 'def f(tx, v):\n    values = {}\n    values["body_json"] = v\n    tx.execute(q, values)',
    "a dict with single quotes": "def f(tx, v):\n    sets = {}\n    sets['title'] = v\n    tx.execute(q, sets)",
    "a creation outside the listed place": 'tx.execute("INSERT INTO tickets (id) VALUES (?)", v)',
    "a creation in the main schema": 'tx.execute("INSERT INTO main.tickets (id) VALUES (?)", v)',
}


def test_the_guard_sees_every_bypass_shape_of_the_review() -> None:
    missed = [name for name, source in BYPASSES.items() if not python_writes(source)]
    assert not missed, missed
    # the SQL files of a migration are scanned too
    assert writes_in("m/009.sql", "UPDATE tickets SET title = trim(title);") == [
        ("<sql>", "update")
    ]


def test_ordinary_statements_are_not_taken_for_writes() -> None:
    quiet = [
        'tx.execute("UPDATE tickets SET status = ? WHERE title = ?", v)',  # the column only in the WHERE
        'tx.execute("UPDATE tickets SET version = version + 1, updated_at = ? WHERE id = ?", v)',
        'tx.execute("SELECT title, body_text FROM tickets WHERE id = ?", v)',
        'tx.execute("UPDATE projects SET title = ? WHERE id = ?", v)',  # another table
        'tx.execute("UPDATE tickets SET status = ? WHERE id IN (SELECT id FROM tickets WHERE title = ?)", v)',
        'def f():\n    """UPDATE tickets SET title = ?  (a docstring)"""\n',
        'def f(out):\n    out["title"] = "x"',  # a dict write in code that runs no SQL
    ]
    assert [src for src in quiet if python_writes(src)] == []


def test_a_second_overwrite_next_to_a_listed_one_changes_the_count() -> None:
    """The review's scenario: a file that is already listed gets one more overwrite; the guard must notice."""
    before = 'def replace_body(tx, v):\n    tx.execute("UPDATE tickets SET body_json = ?, body_text = ? WHERE id = ?", v)\n'
    after = before + '    tx.execute("UPDATE tickets SET body_text = ? WHERE id = ?", v)\n'
    assert python_writes(before) == [("replace_body", "update")]
    assert python_writes(after) == [("replace_body", "update"), ("replace_body", "update")]


def test_scripts_plugins_and_sql_files_are_scanned(
    tmp_path: Path,
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "fix.py").write_text(
        'def go(db):\n    db.execute("UPDATE tickets SET title = ?")\n'
    )
    (tmp_path / "plugins" / "p").mkdir(parents=True)
    (tmp_path / "plugins" / "p" / "plugin.py").write_text(
        'def go(db):\n    db.execute("UPDATE tickets SET body_text = ?")\n'
    )
    (tmp_path / "plugins" / "p" / "m.sql").write_text("UPDATE tickets SET body_json = NULL;")
    assert scan(tmp_path) == {
        ("scripts/fix.py", "go"): {"update": 1},
        ("plugins/p/plugin.py", "go"): {"update": 1},
        ("plugins/p/m.sql", "<sql>"): {"update": 1},
    }
