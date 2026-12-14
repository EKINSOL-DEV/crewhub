"""CL-691: the start check of the owner-request operations, run ALONE against a database FILE.

    python -m crewhub_loops.operations_check <database file>

For the deploy lead, before a deploy, on a COPY of the production database in a clean clone (never
the live file): the same `check_operations` the API runs at every start. It opens the file
read-only (`mode=ro`: never created, no statement that writes, no migration run), binds nothing and
reads no key. It refuses without a path. What is true of the files (as `serve.py`'s own read-only
look says): the database's content never changes, but on a WAL database SQLite may create the
`-wal` and `-shm` side files, or update the shared-memory bookkeeping, even for a reader, when the
folder allows it. Whoever makes the copy: a WAL database's copy must hold its committed WAL
contents (a consistent backup, SQLite's online backup, not the main file alone), or recent rows
are missing from it. A copy whose schema is not the one this program's migrations make is refused
too, with one sentence: an unmigrated copy lacks the rows a new migration adds, and that is not a
difference in the code. So it never meets a rollback onto a newer database (the
one case the API's start check is not strict about, `owner_requests.operations_at_start`).

Exit 0 "ok: N operations agree"; 1 the sentence of the difference; 2 it could not look."""

import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from crewhub_loops.db.migrate import discover

PROG = "crewhub_loops.operations_check"


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0].startswith("-"):
        print(
            f"usage: python -m {PROG} <database file>  (a copy, never the live one)",
            file=sys.stderr,
        )
        return 2
    path = Path(args[0])
    if not path.is_file():
        print(f"{PROG}: no database file at {path}", file=sys.stderr)
        return 2
    from crewhub_loops.domain.owner_requests import operations_problem

    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            have = int(conn.execute("PRAGMA user_version").fetchone()[0])
            known = len(discover())
            if have != known:
                print(
                    f"{PROG}: the database is at schema {have}, this program's migrations make"
                    f" {known}: check a copy migrated by this program",
                    file=sys.stderr,
                )
                return 2
            problem = operations_problem(conn)
            count = int(conn.execute("SELECT count(*) FROM owner_request_operations").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"{PROG}: cannot read the database: {type(exc).__name__}", file=sys.stderr)
        return 2
    if problem is not None:
        print(f"{PROG}: {problem}", file=sys.stderr)  # our own sentence, not an exception's text
        return 1
    print(f"ok: {count} operations agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
