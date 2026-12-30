"""Loose files of Intake that nobody sent (CL-856), in their own folder `<uploads>/intake`. The
ordinary clean-up never enters it, and this one touches nothing outside it.

It acts on rows only: a file without a row stays where it is. While the storage of Intake was not
verified at this start (switched off, absent, damaged) nothing is cleaned up. As for an ordinary
draft (CL-931), an unsent file is set aside first: after an older backup it can be one that was
sent later, and it comes back when the database knows it again."""

import logging
from datetime import date, timedelta
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import erase_traces, intake_erase, intake_notices
from crewhub_loops.domain.intake_files import drop_loose, known
from crewhub_loops.domain.tx import Tx, verified_storage, write_tx
from crewhub_loops.plugins.intake_guard import ID
from crewhub_loops.timeutil import iso_after, utcnow
from crewhub_loops.uploads import limits, store

log = logging.getLogger(__name__)
_LOST = (
    "Intake: the folder of its files is not there, or it is an empty one in the place of a"
    " disk that is not connected. Removed files are tried again later"
)


def start(db: Database, uploads: Path) -> None:
    """Whatever an erase of an earlier run did not get to. Nothing here stops the start."""
    left = erase_traces.of(db)
    left.tell = lambda: _tell(db, left.since)
    if ID in verified_storage(db):
        try:
            first = db.query_one("SELECT min(created_at) AS at FROM p_intake_removals")
            if first is None or first["at"] is None:
                return
            left.later(first["at"])  # until the files are empty no page says that words are gone
        except Exception:
            log.exception("Intake: what was erased before could not be read, it is tried again")
    elif store.intake_root(uploads).is_dir():
        log.warning("Intake: no erase is finished, its storage is off or not verified")
    finish(db, uploads)


def finish(db: Database, uploads: Path) -> None:
    """Every removal line whose words or bytes are still there. It never fails: what could not be
    done now is done later, and until then no page says that it is gone."""
    left = erase_traces.of(db)
    try:
        if ID not in verified_storage(db):
            left.files_left, left.failed = None, True
            return
        with write_tx(db) as tx:
            for project, request, through in intake_erase.unfinished(tx):
                intake_erase.blank(tx, project, request, through)
            # Still inside the write, so no line can come between the look and what is said of it
            there = _remove_files(tx, store.intake_root(uploads))
            left.files_left = there
        left.words_left = False
        left.failed = there is None or bool(there)
    except Exception:
        left.files_left, left.failed = None, True
        log.exception("Intake: what was erased could not be finished now, it is tried again")


def _remove_files(tx: Tx, root: Path) -> frozenset[erase_traces.Request] | None:
    """The requests of which a removed file is still there. None: this is not the folder with the
    files, such as the empty place of a disk that is not connected, so nobody can tell."""
    gone = {
        str(r["storage_key"]): (str(r["project_id"]), str(r["request_id"]))
        for r in tx.query(
            "SELECT project_id, request_id, storage_key FROM p_intake_removals"
            " WHERE storage_key IS NOT NULL"
        )
    }
    if not gone:
        return frozenset()
    if not _ours(tx, root):
        log.warning(_LOST)
        return None
    aside = [(key, path) for _, key, path in store.iter_aside(root) if key in gone]
    tried = [
        (key, _still_there(key, path)) for key, path in [*((k, root / k) for k in gone), *aside]
    ]
    if not _ours(tx, root):  # lost while it was looked at: then "not there" says nothing
        log.warning(_LOST)
        return None
    left = {gone[key]: why for key, why in tried if why}
    if left:
        whys = ", ".join(sorted(set(left.values())))
        log.warning("Intake: removed files of %d requests are still there (%s)", len(left), whys)
    return frozenset(left)


def _ours(tx: Tx, root: Path) -> bool:
    if not store.is_intake_root(root, known(tx) or {}):
        return False
    if why := store.mark_intake(root):  # what was found says enough, the next look tries it again
        log.warning("Intake: its folder cannot be written (%s)", why)
    return True


def _still_there(key: str, path: Path) -> str | None:
    """Why. None: it is gone, and only the disk itself says so."""
    if not store.STORAGE_KEY_RE.fullmatch(key):  # damaged: it could name any file of the computer
        return "its place is damaged"
    try:
        store.discard(path)
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return store.reason(exc)
    return "it is there again"


def _tell(db: Database, since: str | None) -> None:
    with write_tx(db) as tx:
        intake_notices.erase_waits(tx, since or "")


def clean(db: Database, uploads: Path, since: date | None = date.min) -> None:
    """After a round of the ordinary clean-up (`Janitor._round`), with its answer. `since`: when a
    person last let a stopped one go on; the days in `.aside` begin again there. None: it is
    stopped. Then a file the database knows comes back and what a person erased is finished."""
    root = store.intake_root(uploads)
    erase_traces.of(db).again()
    finish(db, uploads)
    if not root.is_dir():
        return
    if ID not in verified_storage(db):
        log.warning("Intake files: nothing is cleaned up, its storage is off or not verified")
        return
    try:
        _clean(db, root, since)
    except Exception:
        log.exception("Intake files: the clean-up failed, what is left stays where it is")


def _clean(db: Database, root: Path, since: date | None) -> None:
    today = utcnow().date()
    with write_tx(db) as tx:  # holds the lock `join` needs: a file is sent or it goes, never both
        if not _ours(tx, root):
            log.warning("Intake files: nothing is cleaned up, the folder of the files is not there")
            return
        rows = tx.query("SELECT project_id, file_id, storage_key, created_at FROM p_intake_files")
        ours = {str(r["storage_key"]) for r in rows}
        for _, key, path in list(store.iter_aside(root)):
            if key in ours:
                try:
                    store.bring_back(root, key, path)
                except OSError:
                    log.warning("Intake files: one file set aside could not be put back")
        if since is None:
            return
        for r in tx.query(
            "SELECT project_id, file_id, storage_key FROM p_intake_files"
            " WHERE request_id IS NULL AND created_at < ?",
            (iso_after(-limits.UNBOUND_TTL_SECONDS),),
        ):
            try:
                store.set_aside(root, r["storage_key"], today)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("Intake files: one unsent file could not be set aside, it stays")
                continue
            drop_loose(tx, r["project_id"], r["file_id"])
    for day, key, path in list(store.iter_aside(root)):
        # A file the database knows stays, also when it could not be put back
        if key not in ours and max(day, since) < today - timedelta(days=limits.ASIDE_DAYS):
            store.discard(path)
    store.prune_aside(root)
