"""The drain predicate: is any agent action in flight? (CL-75; CL-233 step 3.0.)

It used to refuse a migration while an agent action was unfinished, because a controller from
before a deploy talked to herdr directly and nothing on the server could fence it. Since CL-233
nothing runs through agent actions: agents are started by the CLI and the executor is gone. So
nothing can be in flight, the predicate always answers "drained", and an old unfinished row in
the frozen `agent_actions` table can never block a deploy. The name stays because the migration
runner (`require_drained`, every pending batch), the CLI error handler (`DrainRequired`) and the
pre-deploy check (`crewhub-drain-check`, exit codes 0 / 1 / 2) call it.

What protects a migration batch is the write lock it takes first, with a bounded wait, not this
predicate: see docs/deploy.md, "Drain check" (CL-517).
"""

import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from crewhub_loops.db.migrate import EXIT_SCHEMA_NEWER, SchemaNewer, check_opened


class DrainRequired(RuntimeError):  # noqa: N818 (a deploy stop, named for what it asks)
    """A deploy met something in flight (never raised any more; kept for its callers)."""


def blockers(conn: sqlite3.Connection) -> list[str]:  # noqa: ARG001 (the callers' signature)
    """What keeps a deploy from going on: nothing. Empty: drained."""
    return []


def require_drained(conn: sqlite3.Connection) -> None:
    found = blockers(conn)
    if found:
        raise DrainRequired("; ".join(found))


def main(argv: Sequence[str] | None = None) -> int:
    """`crewhub-drain-check [--db PATH]`: read-only; exit 0 drained, 1 in flight, 2 cannot look,
    3 the database was made by a newer version (the one sentence of the runner)."""
    parser = argparse.ArgumentParser(prog="crewhub-drain-check", description=__doc__)
    parser.add_argument("--db", type=Path, help="the database file (default: the API's)")
    args = parser.parse_args(argv)
    try:
        path = args.db
        if path is None:
            from crewhub_loops.settings import Settings

            path = Settings().db_path
        path = Path(os.path.realpath(path))  # a symlink: the real file and its real sidecars
        if not path.is_file():
            print(f"crewhub-drain-check: no database at {path}", file=sys.stderr)
            return 2
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)  # `?`, `#` escaped
        try:
            check_opened(conn)  # CL-292: a database newer than this program: exit 3, not "drained"
            found = blockers(conn)
        finally:
            conn.close()
    except SchemaNewer as exc:
        print(f"crewhub-drain-check: {exc}", file=sys.stderr)
        return EXIT_SCHEMA_NEWER
    except Exception as exc:  # noqa: BLE001 - every way of not looking is exit 2, never 1
        print(
            f"crewhub-drain-check: cannot read the database: {type(exc).__name__}", file=sys.stderr
        )
        return 2
    if found:
        print("; ".join(found))
        return 1
    print("drained: no agent action is in flight")
    return 0


if __name__ == "__main__":
    sys.exit(main())
