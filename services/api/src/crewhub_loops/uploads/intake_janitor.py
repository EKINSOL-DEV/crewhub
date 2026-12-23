"""Loose files of Intake that nobody sent (CL-856), in their own folder `<uploads>/intake`. The
ordinary clean-up never enters it, and this one touches nothing outside it.

It acts on rows only: a file without a row stays where it is. While the storage of Intake was not
verified at this start (switched off, absent, damaged) nothing is cleaned up. As for an ordinary
draft (CL-931), an unsent file is set aside first: after an older backup it can be one that was
sent later, and it comes back when the database knows it again."""

import logging
from datetime import timedelta
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.domain.intake_files import drop_loose
from crewhub_loops.domain.tx import verified_storage, write_tx
from crewhub_loops.plugins.intake_guard import ID
from crewhub_loops.timeutil import iso_after, utcnow
from crewhub_loops.uploads import limits, store

log = logging.getLogger(__name__)


def clean(db: Database, uploads: Path) -> None:
    root = store.intake_root(uploads)
    if not root.is_dir():
        return
    if ID not in verified_storage(db):
        log.warning("Intake files: nothing is cleaned up, its storage is off or not verified")
        return
    try:
        _clean(db, root)
    except Exception:
        log.exception("Intake files: the clean-up failed, what is left stays where it is")


def _clean(db: Database, root: Path) -> None:
    today = utcnow().date()
    with write_tx(db) as tx:  # holds the lock `join` needs: a file is sent or it goes, never both
        rows = tx.query("SELECT project_id, file_id, storage_key, created_at FROM p_intake_files")
        known = {str(r["storage_key"]) for r in rows}
        for _, key, path in list(store.iter_aside(root)):
            if key in known:
                try:
                    store.bring_back(root, key, path)
                except OSError:
                    log.warning("Intake files: one file set aside could not be put back")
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
        if key not in known and day < today - timedelta(days=limits.ASIDE_DAYS):
            store.discard(path)
    store.prune_aside(root)
