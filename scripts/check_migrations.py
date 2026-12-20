"""CL-893: describe migration statements that need review, without running them.

New non-additive migrations require a line in scripts/migrations-not-additive.txt.
Use one exact repository-relative path per line followed by ` # ` and a reason.
The list may be empty. Every added line needs the coordinator's review through
the baseline growth check. Always report the statements, even for listed files.
"""

import os
import re
import sqlite3
from contextlib import closing

import check_baseline_growth as baseline

CORE = "services/api/src/crewhub_loops/db/migrations"
PATHS = (f":(top,glob){CORE}/*.sql", ":(top,glob)plugins/*/migrations/*.sql")


class InventoryError(Exception):
    """A missing base, incomplete inventory or unreadable migration."""


def _migration_path(path: str) -> bool:
    return (
        re.fullmatch(rf"(?:{CORE}|plugins/[^/]+/migrations)/[^/]*\.sql", path) is not None
        and path.isprintable()
        and "\\" not in path
        and not {".", ".."}.intersection(path.split("/"))
    )


def exceptions() -> set[str]:
    """Read the same committed file as the growth check, even in a shallow checkout."""
    name = baseline.MIGRATION_EXCEPTIONS
    try:
        entry = baseline._git("ls-tree", "-z", "HEAD", "--", name)
        match = re.fullmatch(
            rf"100644 blob ([0-9a-f]{{40}}(?:[0-9a-f]{{24}})?)\t{re.escape(name)}\0",
            entry,
        )
        if not match:
            raise InventoryError(f"Expected a regular file at {name}.")
        text = baseline._git("cat-file", "blob", match[1])
    except (OSError, RuntimeError, UnicodeError):
        raise InventoryError(f"Cannot read {name}.") from None
    paths = set()
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip(baseline.BLANK) or line.startswith("#"):
            continue
        path, _, reason = line.partition(" # ")
        if not _migration_path(path) or not reason.strip() or path in paths:
            raise InventoryError(f"Expected one migration path and reason at {name} line {number}.")
        paths.add(path)
    return paths


def inventory(base: str) -> list[tuple[str, str]]:
    """Renames count as additions. Read the blobs from the diff, never the working tree."""
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", base):
        raise InventoryError("Invalid merge base.")
    try:
        failure = "Cannot list the added migrations."
        raw = baseline._git(
            "diff",
            "--raw",
            "-z",
            "--no-abbrev",
            "--diff-filter=A",
            "--no-renames",
            "--no-color",
            "--no-relative",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            base,
            "HEAD",
            "--",
            *PATHS,
        )
        # With -z each addition is one header and one unquoted path, both NUL-terminated.
        fields = raw.split("\0")
        if fields.pop() or len(fields) % 2:
            raise InventoryError(failure)
        header = re.compile(rf":000000 100(?:644|755) {'0' * len(base)} ([0-9a-f]+) A")
        result = []
        for info, path in zip(fields[::2], fields[1::2]):
            entry = header.fullmatch(info)
            if not entry or len(entry[1]) != len(base):
                raise InventoryError("Expected a regular file for each added migration.")
            if not _migration_path(path):
                raise InventoryError("Unsafe migration path.")
            failure = "Cannot read an added migration as UTF-8."
            text = baseline._git("cat-file", "blob", entry[1])
            result.append((path, text))
        return result
    except (OSError, RuntimeError, UnicodeError):
        raise InventoryError(failure) from None


# Let SQLite find boundaries, including the final END of a trigger. The lexer below
# removes comments and hides quoted values from both the verb checks and the gate log.
_TOKEN = re.compile(
    r"""--[^\n]*|/\*.*?(?:\*/|\Z)|'(?:''|[^'])*'|"(?:""|[^"])*"|"""
    r"""\x60(?:\x60\x60|[^\x60])*\x60|\[[^\]]*\]|[\w$]+|\S""",
    re.DOTALL,
)
_NAME = r"[A-Z_][\w$]*"
_TABLE = rf"{_NAME}(?: \. {_NAME})?"
_NEW = rf"(?:IF NOT EXISTS )?{_TABLE}"
_CREATION = re.compile(
    rf"(?:CREATE TABLE {_NEW} \( .+ \)(?: .+)?"
    rf"|CREATE (?:UNIQUE )?INDEX {_NEW} ON {_TABLE} \( .+ \)(?: WHERE .+)?"
    rf"|CREATE TRIGGER {_NEW} .+ ON {_TABLE} .*BEGIN .+ ; END"
    rf"|ALTER TABLE {_TABLE} ADD COLUMN {_NAME}(?: .+)?)"
)
_SEED = re.compile(rf"INSERT INTO {_TABLE}(?: \( {_NAME}(?: , {_NAME})* \))? VALUES \( .+ \)")


def _tokens(text: str) -> list[re.Match[str]]:
    tokens = []
    for match in _TOKEN.finditer(text):
        token = match[0]
        if token.startswith("/*") and not token.endswith("*/"):
            raise InventoryError("unclosed comment")
        if not token.startswith(("--", "/*")):
            tokens.append(match)
    return tokens


def _additive(db: sqlite3.Connection, sql: str, words: list[str]) -> bool:
    shape = " ".join(
        "IDENT" if word[0] in '"[\x60' else "?" if word[0] == "'" else word.upper()
        for word in words
    )
    seed = _SEED.fullmatch(shape) and not re.search(r"\b(?:CONFLICT|SELECT|RETURNING)\b", shape)
    if not seed and not _CREATION.fullmatch(shape):
        return False

    # SQLite looks up the target before parsing a trigger body or an added column.
    # Substitute a fixed in-memory target so a missing table can't hide syntax errors.
    needs_target = shape.startswith(("ALTER TABLE ", "CREATE TRIGGER "))
    if needs_target:
        tokens = _tokens(sql)
        i = 2 if shape.startswith("ALTER ") else shape.split().index("ON") + 1
        last = i + 2 if words[i + 1] == "." else i
        sql = sql[: tokens[i].start()] + "_migration_target" + sql[tokens[last].end() :]

    # Only compile candidates. EXPLAIN never runs a migration. The existing schema
    # is intentionally absent when preparing an index or inserting seed values.
    try:
        db.execute("EXPLAIN " + sql)
    except sqlite3.Error as error:
        return not needs_target and str(error).startswith("no such table:")
    return True


def _describe(words: list[str]) -> str:
    def display(word: str) -> str:
        if word.startswith("'"):
            return "?"
        if word[0] in '"[\x60' and not re.fullmatch(r"[\w .;-]+", word[1:-1]):
            return "<quoted>"
        return word

    return " ".join(display(word) for word in words)


def classify(text: str) -> list[tuple[str, str]]:
    """One verdict per statement. A lost boundary would hide later statements."""
    if "\x00" in text:
        raise InventoryError("invalid SQL text")
    rows = []
    start = 0
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE _migration_target (_placeholder)")
        for end in re.finditer(";", text):
            sql = text[start : end.end()]
            if not sqlite3.complete_statement(sql):
                continue
            start = end.end()
            words = [token[0] for token in _tokens(sql)[:-1]]
            if words:
                kind = "add-only" if _additive(db, sql, words) else "not add-only"
                rows.append((kind, _describe(words)))
    if _tokens(text[start:]):
        raise InventoryError("incomplete SQL statement")
    return rows


def main() -> int:
    try:
        allowed = exceptions()
        # Share the baseline check's exact absent-ref/no-history test and vouched merge parent.
        base = baseline._base()
    except InventoryError as error:
        print(f"Migration inventory failed: {error}")
        return 1
    except baseline.BaseUnavailable:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(
                "NOTE: no merge base of origin/develop in this CI checkout: migrations not checked here"
            )
            return 0
        print(
            "Migration inventory failed: fetch origin/develop with enough history for a merge base."
        )
        return 1
    except (OSError, RuntimeError, UnicodeError):
        print("Migration inventory failed: cannot read the merge base.")
        return 1
    try:
        files = inventory(base)
    except InventoryError as error:
        print(f"Migration inventory failed: {error}")
        return 1
    print(f"New migration files: {len(files)}")
    failed = False
    for name, text in files:
        try:
            rows = classify(text)
        except InventoryError as error:
            print(f"{name}: inventory failed ({error})")
            failed = True
            continue
        verdict = "add-only" if all(k == "add-only" for k, _ in rows) else "not add-only"
        print(f"{name}: {verdict}")
        for number, (kind, statement) in enumerate(rows, 1):
            print(f"  {number}. {kind}: {statement}")
        if verdict == "not add-only" and name not in allowed:
            print(f"FAIL: {name} has no exception in {baseline.MIGRATION_EXCEPTIONS}.")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
