"""CL-877 (A): the server shares ONE sqlite connection (`Database.conn`), and `Database.lock` (an RLock) is what keeps two
threads out of it. Any use of `<something>.conn` outside a `with <something>.lock:` block is a statement on the shared connection
with no lock: it can overlap another thread's statement or a plugin's authorizer window. This reads the source, line by line (so it
is fast): a NEW such use fails here, unless it is one of the few listed below (a process that has no other thread yet, or a
database of its own). A use is "locked" when, climbing out through the enclosing blocks, a `with ...lock:` comes before the `def`."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
USE = re.compile(
    r"\b(?!self\b|tx\b|_tx\b)\w+\.conn\b"
)  # a class's own `self.conn` and a Tx's are not it
WITH_LOCK = re.compile(r"^\s*(?:async\s+)?with\s+[^:]*\.lock\b")
DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)")

# (file, function): why no other thread can be in this connection
NO_OTHER_THREAD = {
    ("api/main.py", "build_state"): "the migration, before the app serves",
    ("api/main.py", "lifespan"): "the start check, before uvicorn serves a request (CL-691)",
    ("auth/agents_cli.py", "open_for_import"): "a command line process",
    ("auth/cli_common.py", "open_db"): "a command line process",
    ("auth/owner_name.py", "name_owner"): "a command line process",
    ("serve.py", "migrate_only"): "a command line process",
    ("seed/features.py", "_import_missing"): "a seed process",
    ("seed/features.py", "main"): "a seed process",
    ("domain/export.py", "read_texts"): "a scratch database of its own",
    ("seed/config_loader.py", "installation_data"): "a scratch database of its own",
}


def _unlocked_uses(source: str) -> list[tuple[str, int]]:
    """`(function, line)` of every use of some `x.conn` that no enclosing `with ...lock:` of its function holds."""
    lines = source.splitlines()
    found: list[tuple[str, int]] = []
    for at, text in enumerate(lines):
        if ".conn" not in text or not USE.search(text) or text.lstrip().startswith("#"):
            continue
        depth, locked, name = len(text) - len(text.lstrip()), False, "<module>"
        for above in range(at - 1, -1, -1):
            before = lines[above]
            indent = len(before) - len(before.lstrip())
            if not before.strip() or before.lstrip().startswith(("#", ")")) or indent >= depth:
                continue  # (a `)` closing a signature is not a block)
            depth = indent
            if WITH_LOCK.match(before):
                locked = True
                break
            if (found_def := DEF.match(before)) is not None:
                name = found_def.group(1)
                break
        if not locked:
            found.append((name, at + 1))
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
        new += [
            f"{name}:{line} in {fn}"
            for fn, line in _unlocked_uses(text)
            if (name, fn) not in NO_OTHER_THREAD
        ]
    assert new == [], "take `with db.lock:` around it: " + ", ".join(new)
    # the reader itself bites: a use outside the lock is seen, one inside (also a nested block) is not
    assert _unlocked_uses("def f(db):\n    return db.conn.execute('x')\n") == [("f", 2)]
    held = (
        "def f(db):\n    with db.lock:\n        for r in db.conn.execute('x'):\n            pass\n"
    )
    assert _unlocked_uses(held) == []
    assert _unlocked_uses("def f(db):\n    with db.lock:\n        pass\n    return db.conn\n") == [
        ("f", 4)
    ]
