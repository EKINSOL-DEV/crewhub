"""CL-878: the read window of `Database.reading()`.

A `ReadTx` holds no connection and no cursor that a caller can keep: it has three ways to read, each
of which fetches its rows before it returns. It belongs to the thread that opened the window and to
its `with` block: another thread (which does not own the database lock), or any use after the block,
is refused. It is a `Reader` (`domain/common.py`): a helper that reads takes it like a `Database`.
"""

import sqlite3
import threading
from typing import Any, NoReturn


class ReadWindowError(RuntimeError):
    """A `ReadTx` used outside its `with` block, or by a thread other than its opener."""


class ReadTx:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.__conn: sqlite3.Connection | None = conn
        self.__owner = threading.get_ident()

    def __copy__(self) -> "ReadTx":
        raise TypeError("a read window is not copied: its end would not reach the copy")

    def __deepcopy__(self, memo: object) -> "ReadTx":
        raise TypeError("a read window is not copied: its end would not reach the copy")

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError("a read window is not copied or pickled")

    def _end(self) -> None:
        self.__conn = None  # (the window is over: every method refuses from here on)

    def __use(self) -> sqlite3.Connection:
        conn = self.__conn
        if conn is None:
            raise ReadWindowError("a read window is used inside its own `with` block only")
        if threading.get_ident() != self.__owner:
            raise ReadWindowError("a read window is used by the thread that opened it only")
        return conn

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        return self.__use().execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.__use().execute(sql, params).fetchone()
        return row

    def query_tuples(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[tuple[Any, ...]]:
        """The rows as plain tuples (no `Row` per row: measurable on a long history read)."""
        cur = self.__use().cursor()
        try:
            cur.row_factory = None
            rows: list[tuple[Any, ...]] = cur.execute(sql, params).fetchall()
        finally:
            cur.close()
        return rows
