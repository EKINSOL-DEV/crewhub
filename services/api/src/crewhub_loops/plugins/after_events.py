"""CL-936: tell a plugin what happened, after it was saved (the hook `after_event`).

`events` is the durable list, so nothing is queued apart: each plugin has one mark, how far it was
told. An event is read from the saved rows only, so a change that is taken back is never told, and
a plugin that fails never touches the write it is told of.

What a plugin gets is what the live stream gives a reader who is nobody in particular
(`event_visibility`): no chat, no notice for one person, no administration, and the payload as that
reader gets it. Right before each call the project's switch and the approval of the plugin are read
again, by the rule its routes follow. Off or revoked at that moment: that event is passed by and
never told later. The moment of telling decides, not the moment of the event.

At least once: after a crash the last one can come again, with the same `seq`."""

import logging
import sqlite3
from collections import deque
from collections.abc import Callable
from datetime import timedelta
from typing import Final

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.event_visibility import Viewer, sent_payload, stream_clause
from crewhub_loops.domain.tx import Tx, Written, told_by_a_plugin, write_tx
from crewhub_loops.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

EVERY_S: Final = 5
BATCH: Final = 50
TRIES: Final = 5  # then this event is passed by, so one bad event never holds up the rest
KEPT: Final = timedelta(days=7)  # a plugin that was away longer does not hear all of it


def new_echoes() -> Written:
    return deque(maxlen=10_000)


class AfterEvents:
    """The telling of ONE plugin. One run at a time (its own timer), so its events keep their
    order and a slow plugin holds up no other."""

    def __init__(
        self,
        db: Database,
        plugin_id: str,
        deliver: Callable[..., None],
        may_hear: Callable[[str], bool],
        echoes: Written,
    ) -> None:
        self._db, self.plugin_id = db, plugin_id
        self._deliver, self._may_hear = deliver, may_hear
        self._echoes = echoes
        self._tries = 0

    def begin(self) -> None:
        """At the start, before anything is served: from here on, or where it was."""
        with write_tx(self._db) as tx:
            mark = _mark(tx, self.plugin_id)
            if mark is None:
                old = tx.query_one("SELECT coalesce(max(seq), 0) AS seq FROM events")
            else:
                old = tx.query_one(
                    "SELECT coalesce(max(seq), 0) AS seq FROM events WHERE seq > ? AND ts < ?",
                    (mark, to_iso(utcnow() - KEPT)),
                )
            assert old is not None
            if mark is None or old["seq"] > mark:
                _save(tx, self.plugin_id, int(old["seq"]))

    def run(self, stopped: Callable[[], bool] = lambda: False) -> None:
        while not stopped():
            rows, unheard = self._next()
            if not rows:
                if unheard:
                    self._keep(unheard)
                return
            for row in rows:
                if stopped() or not self._tell(row):
                    return

    def _next(self) -> tuple[list[sqlite3.Row], int]:
        """The next events a plugin may hear at all, and the last saved one when that is new."""
        rule, values = stream_clause(Viewer(None))
        with self._db.reading() as reader:
            mark = _mark(reader, self.plugin_id) or 0
            newest = reader.query_one("SELECT coalesce(max(seq), 0) AS seq FROM events")
            assert newest is not None
            rows = reader.query(
                "SELECT e.* FROM events e WHERE e.seq > :mark AND e.project_id IS NOT NULL"  # noqa: S608
                f" AND ({rule}) ORDER BY e.seq LIMIT :most",
                {**values, "mark": mark, "most": BATCH},
            )
        return rows, int(newest["seq"]) if newest["seq"] > mark else 0

    def _tell(self, row: sqlite3.Row) -> bool:
        """False: it failed, and the same event comes again in the next run."""
        seq, project = int(row["seq"]), str(row["project_id"])
        echo = any(first <= seq <= last for first, last in tuple(self._echoes))
        if not echo and self._may_hear(project):
            token = told_by_a_plugin.set(self._echoes)
            try:
                self._deliver(
                    event_type=str(row["type"]),
                    ticket_id=row["ticket_id"],
                    seq=seq,
                    project=project,
                    payload=sent_payload(row, history=False),
                )
            except BaseException as error:  # noqa: BLE001 - its own thread: nothing else may end it
                self._tries += 1
                log.warning(
                    "plugin %s: after_event failed for event %d, try %d of %d (%s)",
                    self.plugin_id,
                    seq,
                    self._tries,
                    TRIES,
                    type(error).__name__,
                )
                if self._tries < TRIES:
                    return False
            finally:
                told_by_a_plugin.reset(token)
        self._tries = 0
        self._keep(seq)
        return True

    def _keep(self, seq: int) -> None:
        with write_tx(self._db) as tx:
            _save(tx, self.plugin_id, seq)


def _mark(reader: Reader, plugin_id: str) -> int | None:
    row = reader.query_one("SELECT seq FROM plugin_event_marks WHERE plugin_id = ?", (plugin_id,))
    return None if row is None else int(row["seq"])


def _save(tx: Tx, plugin_id: str, seq: int) -> None:
    """Never back: what was told stays told."""
    tx.execute(
        "INSERT INTO plugin_event_marks (plugin_id, seq) VALUES (?, ?)"
        " ON CONFLICT (plugin_id) DO UPDATE SET seq = excluded.seq WHERE excluded.seq > seq",
        (plugin_id, seq),
    )
