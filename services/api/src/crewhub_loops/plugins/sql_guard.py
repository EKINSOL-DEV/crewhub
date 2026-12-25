"""CL-877: what a plugin's SQL may do, decided by SQLite itself.

SQLite's authorizer is asked, while a statement is compiled, what the statement is about to do: read
a column, insert into a table, drop one. It sees the RESOLVED table (a quoted name, a comment, a
`WITH`, an upper-case spelling and a trigger's own writes all come out the same), so no text of the
SQL is read here. Everything not named below is refused: the rule fails closed.

A plugin statement may

- read ordinary tables (private Intake records stay behind the host interface, and a draft of
  settings is nobody's before it is published);
- through `ctx.write()` only: insert into, update and delete from a table named `p_<id>_...`.

Anything else (a write to another table, DDL, ATTACH, PRAGMA, a transaction or savepoint command)
is refused with a `PluginError` that names the plugin and, where SQLite gives one, the object.

The authorizer belongs to a CONNECTION, which the whole server shares. So:

- `authorized` takes `Database.lock` (an RLock) itself, for the one statement: no other thread that
  respects the lock is inside the connection while the rule is set. The connection is private to
  `Database` (CL-878: `reading()`, `write()` and `exclusive()` all hold the lock, and a test fails
  on a module outside `db/` that names it), and the rule is set by `Database.authorizing`;
- the judge also answers OK for any thread but the one that set it (a second net, for a core
  statement that slipped past the lock: it is never judged by a plugin's rule);
- the rule is set for ONE statement, by the thread that runs it, with no `await` in between, and is
  always put back. Setting an authorizer expires the connection's cached statements (one that is
  running on another thread finishes first), so the plugin's statement is always compiled under the
  rule. Python cannot read the authorizer that was set before, and the server sets none of its own,
  so none is put back; a window inside a window is refused.
"""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from crewhub_loops.db.connection import AuthorizerBusyError, Database
from crewhub_loops.domain import plugin_checks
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
# the words of the refusal for the actions an author can meet; any other action is its number
_WORDS = {
    sqlite3.SQLITE_CREATE_TABLE: "create table",
    sqlite3.SQLITE_DROP_TABLE: "drop table",
    sqlite3.SQLITE_ALTER_TABLE: "alter table",
    sqlite3.SQLITE_CREATE_INDEX: "create index",
    sqlite3.SQLITE_DROP_INDEX: "drop index",
    sqlite3.SQLITE_CREATE_TRIGGER: "create trigger",
    sqlite3.SQLITE_DROP_TRIGGER: "drop trigger",
    sqlite3.SQLITE_CREATE_VIEW: "create view",
    sqlite3.SQLITE_DROP_VIEW: "drop view",
    sqlite3.SQLITE_PRAGMA: "pragma",
    sqlite3.SQLITE_ATTACH: "attach",
    sqlite3.SQLITE_DETACH: "detach",
    sqlite3.SQLITE_TRANSACTION: "transaction command",
    sqlite3.SQLITE_SAVEPOINT: "savepoint command",
}
log = logging.getLogger(__name__)
_slipped_logged = False  # once per process


def deny_private(
    action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None
) -> int:
    """SQLite resolves aliases and views before invoking this rule, including in migrations."""
    if action in _WRITES or action == sqlite3.SQLITE_READ:
        table = (arg1 or "").lower()
        if table.startswith("p_intake_") or table == "plugin_setting_drafts":  # not published yet
            return _DENY
    return _OK


def _target(action: int, arg1: str | None, arg2: str | None) -> str:
    """What the refusal names: the table of a write, the object of the other actions where SQLite
    gives one, the action's word otherwise."""
    word = _WORDS.get(action)
    obj = arg2 if action == sqlite3.SQLITE_SAVEPOINT else arg1
    if action in _WRITES and str(arg1).lower().startswith("sqlite_"):
        return (
            "a schema change"  # (SQLite asks about its own schema table first, DROP TABLE included)
        )
    if action in _WRITES:
        return f"a write to {str(arg1)[:64]}"
    if word is None:
        return f"action {action}"
    return f"{word} {str(obj)[:64]}" if obj else word


def _report_slipped() -> None:
    """The second net fired: a statement from another thread reached a plugin's authorizer, so some
    core code used the connection without `Database.lock` (the invariant of
    `Database` broke). Said once per process, with no SQL text; the
    statement was let through, as before."""
    global _slipped_logged  # noqa: PLW0603 - once per process
    if _slipped_logged:
        return
    _slipped_logged = True
    try:
        log.warning(
            "a statement from another thread reached a plugin's authorizer:"
            " a core use of the connection without Database.lock"
        )
    except BaseException:  # noqa: BLE001, S110 - a log call never stops a plugin's statement
        pass


def refuse_in_check(plugin_id: str) -> None:
    """CL-854: the write that asks a check holds the one connection, so a check that reads would
    wait for its own write until it is too late. Refused at once, in words for who wrote it."""
    if plugin_checks.checking.get():
        said = f"plugin {plugin_id}: a check may not use the database: it decides on `change` alone"
        log.warning("%s", said)
        raise PluginError(said, reason="database_in_check", plugin=plugin_id)


@contextmanager
def authorized(db: Database, plugin_id: str, prefix: str, *, may_write: bool) -> Iterator[None]:
    """Hold the connection to a plugin's rule for the statements run inside the block (ONE call:
    the rows must be fetched inside it), under the database's lock, then put it back whatever
    happened. The connection never leaves `Database` (`authorizing` sets and clears the rule)."""
    refuse_in_check(plugin_id)  # also with a `ctx.read` that was taken before the check
    owner = threading.get_ident()
    own = prefix.lower()
    refused: list[str] = []
    slipped: list[None] = []

    def judge(
        action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None
    ) -> int:
        if threading.get_ident() != owner:
            slipped.append(None)  # (reported once, after the window: never from the callback)
            return _OK  # another thread's statement is none of this plugin's business
        if deny_private(action, arg1, arg2, dbname, source) == _DENY:
            refused.append("private plugin data")
            return _DENY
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
        refused.append(_target(action, arg1, arg2))
        return _DENY

    try:
        with db.authorizing(judge):
            try:
                yield
            except sqlite3.DatabaseError:
                if refused:
                    rule = f"a table named {prefix}... only" if may_write else "no table at all"
                    raise PluginError(
                        f"plugin {plugin_id}: a statement here may write {rule}"
                        f" (refused: {refused[0]})"
                    ) from None
                raise
    except AuthorizerBusyError:
        raise PluginError(
            f"plugin {plugin_id}: a statement cannot be run inside a statement"
        ) from None
    finally:
        if slipped:
            _report_slipped()
