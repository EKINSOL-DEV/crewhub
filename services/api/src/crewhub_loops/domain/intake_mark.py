"""CL-856: how crewhub notices at a start that an older copy of its database was put back.

After an older copy everything in it is old, a choice of what requesters see too, and that Intake
was closed later is gone. So an empty file stands beside the database, made anew at every closing,
and the database keeps its change time (ctime). A copy or an archive that is unpacked cannot keep
that time. Is it another one at a start, or can it not be told, then Intake counts as closed in
every project until an admin chooses again (`intake_reopened`).

* A closing takes the time out of the database in its own transaction, so a stop in between is
  doubt. Once it is saved the old file goes first and then the new one is made: what fails leaves
  no file, or none that is known.
* A change renews the file only when it was still right just before. Doubt that a start has not
  seen yet is never taken away by it.
* Nothing here stops a start or a closing. When the time cannot be taken out, the file goes at once.
* Not noticed: a whole disk or a snapshot put back, and a folder that was moved aside and is moved
  back. Those keep every time as it was, so the guides have the file removed by hand."""

import logging
import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crewhub_loops.db.connection import Database, delegated_in_flight
from crewhub_loops.fault_record import outside
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:  # a runtime import of either would be a cycle
    from crewhub_loops.domain.common import Reader
    from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

NAME = "intake-closed"
KEY = "intake_closed_mark"
OLDER_COPY = "intake.older_copy"
AGAIN_S = 3600.0
EVENTS = frozenset({"project.archived", "project.restored"})
_OF_THE_PLUGIN = frozenset({"plugins.disable", "plugins.review"})
_BY_TARGET = {
    "plugins.builtin.remove": "intake",
    "plugins.builtin.restore": "intake",
    "feature.global.set": "roles_enforced",
    OLDER_COPY: "intake",
}


def closes(action: str, target: str, evidence: dict[str, Any]) -> bool:
    """The audit lines that `intake_reopened` counts. Of an account: every change, that is less
    to go wrong than asking which."""
    if action in _OF_THE_PLUGIN:
        return evidence.get("plugin") == "intake"
    return action == "users.update" or (action in _BY_TARGET and _BY_TARGET[action] == target)


def _path(database: str) -> Path | None:
    return None if database in ("", ":memory:") else Path(database).with_name(NAME)


def _time_of(path: Path) -> str | None:
    try:
        found = path.lstat()
    except FileNotFoundError:
        return None
    return str(found.st_ctime_ns) if stat.S_ISREG(found.st_mode) else None


def _known(reader: "Reader") -> str | None:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (KEY,))
    return None if row is None else str(row["value"])


def _right(reader: "Reader", path: Path) -> bool:
    known = _known(reader)
    try:
        return known is not None and known == _time_of(path)
    except OSError:
        return False


def closing(tx: "Tx") -> None:
    """In the transaction of the closing. `write_tx` renews the file once that is saved."""
    path = _path(tx.database)
    if path is None:
        return
    try:
        tx.renew_mark = tx.renew_mark or _right(tx, path)
        tx.execute("DELETE FROM meta WHERE key = ?", (KEY,))
    except sqlite3.Error as exc:
        if not tx.conn.in_transaction:
            raise  # SQLite ended it: nothing of the closing is saved
        tx.renew_mark = False
        log.error("Intake: its closing could not be noted (%s)", type(exc).__name__)
        outside()  # when the closing itself fails after this, the file does not come back
        try:
            path.unlink(missing_ok=True)
        except OSError as left:
            log.error("Intake: the file %s could not be removed (%s)", path, type(left).__name__)


def renew(db: Database) -> bool:
    """A new file, then its time. Under the write lock: two closings at once end with one pair."""
    path = _path(db.path)
    # A confirmed request of an agent saves once: the regular round makes the file then
    if path is None or delegated_in_flight.get() is not None:
        return True
    try:
        with db.write() as conn:
            conn.execute("DELETE FROM meta WHERE key = ?", (KEY,))
            outside()
            path.unlink(missing_ok=True)
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
            os.close(os.open(path, flags, 0o600))
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
                (KEY, _time_of(path), now_iso()),
            )
    except Exception as exc:  # noqa: BLE001 - the closing is saved: its caller never gets an error
        log.error(
            "Intake: the file %s could not be made (%s). Look at the free space and the rights of"
            " the folder.",
            path,
            type(exc).__name__,
        )
        return False
    return True


def missing(reader: "Reader", db: Database) -> bool:
    """The last closing is not written down beside the database: an admin is told."""
    return _path(db.path) is not None and _known(reader) is None


class Mark:
    """Of one running server. Before its start has looked, or when that failed, it renews nothing:
    the next start looks again."""

    def __init__(self, db: Database) -> None:
        self._db, self._looked, self._next = db, False, 0.0

    def start(self) -> bool:
        """Before any request is answered. False: there is doubt and it could not be saved, so
        Intake has to stay off."""
        from crewhub_loops.domain import audit  # noqa: PLC0415 - the import cycle
        from crewhub_loops.domain.tx import write_tx  # noqa: PLC0415

        path = _path(self._db.path)
        try:
            if path is not None and not _right(self._db, path):
                if self._db.query_one(
                    "SELECT 1 FROM audit_entries WHERE action = 'plugins.enable'"
                    " AND json_extract(evidence, '$.plugin') = 'intake' LIMIT 1"
                ):
                    log.warning(
                        "Intake: an older copy of the database may have been put back. In every"
                        " project requesters see only the outcome, until an admin chooses again."
                    )
                    with write_tx(self._db) as tx:
                        audit.record(
                            tx,
                            actor_id="system",
                            action=OLDER_COPY,
                            target_id="intake",
                            outcome="closed",
                        )
                self._try()
        except Exception:
            log.exception("Intake stays off: whether an older copy was put back is not saved")
            return False
        self._looked = True
        return True

    def _try(self) -> None:
        self._next = 0.0 if renew(self._db) else time.monotonic() + AGAIN_S

    def sweep(self) -> None:
        """Every few seconds: one row. A file that could not be made is tried again each hour."""
        if self._looked and time.monotonic() >= self._next and missing(self._db, self._db):
            self._try()
