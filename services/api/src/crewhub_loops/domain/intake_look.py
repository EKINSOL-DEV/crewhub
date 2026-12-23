"""Reading Intake without any way to write (CL-856)."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain.tx import Tx, not_frozen, verified_storage


class Look(ReadTx):
    """One read window in which every question is asked once: the projects share most of them, and
    within the window an answer cannot change. It has no way to write."""

    def __init__(self, window: ReadTx, verified: frozenset[str]) -> None:
        self._window = window
        self._rows: dict[object, list[sqlite3.Row]] = {}
        self.verified_plugin_storage = verified

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        asked = (sql, tuple(params.items()) if isinstance(params, dict) else params)
        if asked not in self._rows:
            self._rows[asked] = self._window.query(sql, params)
        return list(self._rows[asked])

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        return next(iter(self.query(sql, params)), None)

    def query_tuples(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self.query(sql, params)]

    def assert_not_frozen(self, actor_id: str) -> None:
        not_frozen(self, actor_id)


@contextmanager
def looking(db: Database) -> Iterator[Tx]:
    """What a page reads while no change can be recorded. The type is its reading half only: every
    way to write is missing."""
    with db.reading() as window:
        yield cast(Tx, Look(window, verified_storage(db)))
