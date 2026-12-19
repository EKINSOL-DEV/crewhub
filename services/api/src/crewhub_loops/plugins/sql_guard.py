"""CL-877: what a plugin's SQL may do, decided by SQLite itself.

SQLite's authorizer is asked, while a statement is compiled, what the statement is about to do: read
a column, insert into a table, drop one. It sees the RESOLVED table (a quoted name, a comment, a
`WITH`, an upper-case spelling and a trigger's own writes all come out the same), so no text of the
SQL is read here. Everything not named below is refused: the rule fails closed.

A plugin statement may

- read (a SELECT, a column, a function);
- through `ctx.write()` only: insert into, update and delete from a table named `p_<id>_...`.

Anything else (a write to another table, DDL, ATTACH, PRAGMA, a transaction or savepoint command)
is refused with a `PluginError` that names the plugin and the table.

The authorizer belongs to a CONNECTION, which the whole server shares. It is therefore set for ONE
statement only, by the thread that runs it, with no `await` in between, and always put back:

- a plugin's write transaction already holds `Database.lock` (an RLock) for its whole block, and
  `ctx.read` takes the same lock around its one statement;
- the judge answers OK for any thread but the one that set it, so a core statement on another thread
  (a raw `db.conn` read of the stream, say) is never judged by a plugin's rule;
- the same thread cannot run a core statement meanwhile: the window is a synchronous call, and the
  server registers no SQL function that calls back into Python.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from crewhub_loops.plugins.errors import PluginError

_OK = sqlite3.SQLITE_OK
_DENY = sqlite3.SQLITE_DENY
_READS = frozenset(
    {
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    }
)
_WRITES = frozenset({sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE})


@contextmanager
def authorized(
    conn: sqlite3.Connection, plugin_id: str, prefix: str, *, may_write: bool
) -> Iterator[None]:
    """Hold the connection to a plugin's rule for the statements run inside the block (ONE call:
    the rows must be fetched inside it), then put it back whatever happened."""
    owner = threading.get_ident()
    own = prefix.lower()
    refused: list[str] = []

    def judge(
        action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None
    ) -> int:
        if threading.get_ident() != owner:
            return _OK  # another thread's statement is none of this plugin's business
        if action in _READS:
            return _OK
        if (
            may_write
            and action in _WRITES
            and dbname in (None, "main")
            and isinstance(arg1, str)
            and arg1.lower().startswith(own)
        ):
            return _OK
        refused.append(str(arg1)[:64] if action in _WRITES else f"action {action}")
        return _DENY

    conn.set_authorizer(judge)
    try:
        yield
    except sqlite3.DatabaseError:
        if refused:
            rule = f"a table named {prefix}... only" if may_write else "no table at all"
            raise PluginError(
                f"plugin {plugin_id}: a statement here may write {rule} (refused at {refused[0]})"
            ) from None
        raise
    finally:
        conn.set_authorizer(None)
