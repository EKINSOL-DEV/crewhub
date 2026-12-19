"""CL-877 (A): the server shares ONE sqlite connection (`Database.conn`), and `Database.lock` (an RLock) is what keeps two
threads out of it. Any use of `<db>.conn` outside a `with <db>.lock:` block, with the SAME `<db>`, is a statement on the shared
connection with no lock: it can overlap another thread's statement or a plugin's authorizer window. So is a name made from it
inside the block (`tx = Tx(db.conn)`) that is used again after the block. This reads the source, line by line (fast): a NEW
such use fails here, unless it is one of the few reviewed lines listed below (no other thread can be in that connection)."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
# `<receiver>.conn`: a name, a dotted path or a call (`get_db()`); a class's own `self.conn` and a Tx's are not it
USE = re.compile(r"((?:[A-Za-z_]\w*(?:\([^()]*\))?\.)*[A-Za-z_]\w*(?:\([^()]*\))?)\.conn\b")
OWN = {"self", "tx", "_tx"}
WITH = re.compile(r"^\s*(?:async\s+)?with\s")
DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)")

# (file, function, the line's text): why no other thread can be in this connection at THAT line
NO_OTHER_THREAD = {
    (
        "api/main.py",
        "build_state",
        "backup_gate.migrate(db.conn, settings)",
    ): "the migration, before the app serves",
    (
        "api/main.py",
        "lifespan",
        "operations_at_start(state.db.conn)",
    ): "the start check, before uvicorn serves (CL-691)",
    ("auth/agents_cli.py", "open_for_import", "source.backup(copy.conn)"): "a command line process",
    ("auth/agents_cli.py", "open_for_import", "migrate(copy.conn)"): "a command line process",
    ("auth/agents_cli.py", "open_for_import", "current_version(db.conn)"): "a command line process",
    (
        "auth/cli_common.py",
        "open_db",
        "backup_gate.migrate(db.conn, settings)",
    ): "a command line process",
    ("auth/owner_name.py", "name_owner", "answer(db.conn, settings)"): "a command line process",
    (
        "serve.py",
        "migrate_only",
        "backup_gate.migrate(db.conn, settings, directory)",
    ): "a command line process",
    (
        "seed/features.py",
        "_import_missing",
        "backup_gate.migrate(db.conn, settings)",
    ): "a seed process",
    ("seed/features.py", "main", "backup_gate.migrate(db.conn, settings)"): "a seed process",
    (
        "plugins/context.py",
        "_window",
        "self._tx.conn, self._lock",
    ): "handed to `authorized`, which takes the lock",
    (
        "plugins/context.py",
        "_window",
        "if self._dead or not self._tx.conn.in_transaction:",
    ): "reads one flag and runs no statement",
    (
        "plugins/context.py",
        "_window",
        "if not self._tx.conn.in_transaction:",
    ): "reads one flag, holding the lock of the window",
    ("domain/export.py", "read_texts", "migrate(scratch.conn)"): "a scratch database of its own",
    (
        "seed/config_loader.py",
        "installation_data",
        "migrate(scratch.conn)",
    ): "a scratch database of its own",
    (
        "seed/config_loader.py",
        "installation_data",
        "for r in scratch.conn.execute(",
    ): "a scratch database of its own",
    (
        "seed/config_loader.py",
        "installation_data",
        "base = scratch.conn.execute(",
    ): "a scratch database of its own",
}


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _skip(line: str) -> bool:
    return not line.strip() or line.lstrip().startswith(
        ("#", ")")
    )  # (a `)` closing a signature is no block)


def _uses(source: str) -> list[tuple[str, int, str, str]]:
    """`(function, line number, what, the line's text)` for every `x.conn` no `with x.lock:` of its function holds, and for
    every name made from one inside such a block that is used again after the block."""
    lines = source.splitlines()
    found: list[tuple[str, int, str, str]] = []
    for at, text in enumerate(lines):
        if ".conn" not in text or text.lstrip().startswith("#"):
            continue
        for used in USE.finditer(text):
            receiver = used.group(1)
            if receiver in OWN:
                continue
            held = re.compile(
                r"(?<![\w.])" + re.escape(receiver) + r"\.lock\b"
            )  # the SAME receiver, whole
            depth, name, def_depth, block = _indent(text), "<module>", -1, None
            for above in range(at - 1, -1, -1):
                before = lines[above]
                if _skip(before) or _indent(before) >= depth:
                    continue
                depth = _indent(before)
                if block is None and WITH.match(before) and held.search(before):
                    block = above  # (keep climbing: the function's name and depth are still wanted)
                if (found_def := DEF.match(before)) is not None:
                    name, def_depth = found_def.group(1), depth
                    break
            if block is None:
                found.append((name, at + 1, "unlocked", text.strip()))
                continue
            alias = re.match(
                rf"^\s*(\w+)\s*=\s*(?:Tx\()?{re.escape(receiver)}\.conn(?:\.cursor\(\))?\)?\s*$",
                text,
            )
            if alias is None:
                continue
            end = next(
                (
                    i
                    for i in range(block + 1, len(lines))
                    if not _skip(lines[i]) and _indent(lines[i]) <= _indent(lines[block])
                ),
                len(lines),
            )
            word = re.compile(rf"\b{alias.group(1)}\b")
            for after in range(end, len(lines)):
                if (
                    not _skip(lines[after])
                    and _indent(lines[after]) <= max(def_depth, 0)
                    and after > end
                ):
                    break
                if word.search(lines[after]):
                    found.append((name, after + 1, "outlives the lock", lines[after].strip()))
                    break
    return found


def test_no_use_of_the_shared_connection_outside_its_lock() -> None:
    new = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "connection.py":
            continue
        text = path.read_text()
        if ".conn" not in text:
            continue
        name = path.relative_to(SRC).as_posix()
        for fn, line, what, shown in _uses(text):
            if what == "unlocked" and any(
                (name, fn, snippet) == key and snippet in shown
                for key in NO_OTHER_THREAD
                for snippet in [key[2]]
            ):
                continue
            new.append(f"{name}:{line} in {fn} ({what})")
    assert new == [], "take `with <db>.lock:` around it, all of it: " + ", ".join(new)
    # the reader bites, one case per shape: outside; inside a nested block (fine); after the block; a lock that is not
    # the database's; a call as the receiver; a name made inside the block and used after it
    kinds = lambda source: [(fn, what) for fn, _, what, _ in _uses(source)]  # noqa: E731
    assert kinds("def f(db):\n    return db.conn.execute('x')\n") == [("f", "unlocked")]
    assert (
        kinds(
            "def f(db):\n    with db.lock:\n        for r in db.conn.execute('x'):\n            pass\n"
        )
        == []
    )
    assert kinds("def f(db):\n    with db.lock:\n        pass\n    return db.conn\n") == [
        ("f", "unlocked")
    ]
    assert kinds("def f(db, ch):\n    with ch.lock:\n        return db.conn.execute('x')\n") == [
        ("f", "unlocked")
    ]
    assert kinds("def f():\n    return get_db().conn.execute('x')\n") == [("f", "unlocked")]
    # the receiver must be the same name, whole: `other_db.lock` and `x.db.lock` are not `db.lock`
    assert kinds(
        "def f(db, other_db):\n    with other_db.lock:\n        return db.conn.execute('x')\n"
    ) == [("f", "unlocked")]
    assert kinds("def f(db, x):\n    with x.db.lock:\n        return db.conn.execute('x')\n") == [
        ("f", "unlocked")
    ]
    assert kinds(
        "def f(db):\n    with db.lock:\n        tx = Tx(db.conn)\n    return tx.query('x')\n"
    ) == [("f", "outlives the lock")]
    assert (
        kinds(
            "def f(db):\n    with db.lock:\n        tx = Tx(db.conn)\n        return tx.query('x')\n"
        )
        == []
    )
