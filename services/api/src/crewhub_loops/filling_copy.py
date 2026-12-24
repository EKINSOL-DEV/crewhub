"""CL-853: the copy of the database from just before the first filling of the project roles.

The filling cannot be undone, so the server makes this copy itself, inside the write lock of the
filling and before its first row: nobody can write between the two. No good copy, no filling. No
clean-up knows this name, so only a person removes it."""

import logging
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from crewhub_loops import checked_copy
from crewhub_loops.api.errors import ApiError
from crewhub_loops.fault_record import outside

log = logging.getLogger(__name__)

MARGIN = 200 << 20  # what stays free for the work that goes on
NO_COPY = (
    "No good copy of the database could be made, so nothing was filled in. Look at the room on the"
    " disk and at the log of the server."
)


class CopyBefore:
    def __init__(self, database: Path, folder: Path) -> None:
        self._database, self._folder = database, folder
        self.made: Path | None = None

    def make(self) -> str:
        """The name of the checked copy. The caller holds the write lock and has written nothing."""
        # Under 32 characters without a break: the audit list takes a longer one for a key
        name = f"before-roles-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
        outside()
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            # half a copy of an earlier try would take the room it needs
            (self._folder / checked_copy.TMP).unlink(missing_ok=True)
            self._need_room()
            if (self._folder / name).exists():  # another try in the same second
                raise FileExistsError(name)
            self.made = checked_copy.copy(self._database, self._folder / name)
        except (OSError, sqlite3.Error, checked_copy.CopyFailed, checked_copy.Damaged):
            log.exception("The copy before the first filling of the roles could not be made")
            raise ApiError("unavailable", NO_COPY, {"reason": "no_copy"}) from None
        log.info("The copy before the first filling of the roles: %s", self.made)
        return name

    def _need_room(self) -> None:
        wal = self._database.with_name(self._database.name + "-wal")
        size = self._database.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
        free = shutil.disk_usage(self._folder).free
        if free < size + MARGIN:
            raise OSError(f"{(size + MARGIN) >> 20} MB needed, {free >> 20} MB free")

    def take_back(self) -> None:
        """The filling was refused after all: a copy of nothing special would only take room."""
        if self.made is None:
            return
        outside()
        try:
            self.made.unlink()
        except OSError as exc:
            log.warning("%s could not be removed (%s)", self.made, type(exc).__name__)
        self.made = None
