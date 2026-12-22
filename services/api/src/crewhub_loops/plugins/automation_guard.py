"""Preserve an older standalone plugin's identity before loading the comparison package."""

import logging
import sqlite3
from collections.abc import Collection
from pathlib import Path

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID
from crewhub_loops.plugins import bundled, migrations

log = logging.getLogger(__name__)


def external_folder(folder: Path) -> bool:
    """Never relax validation of a shipped package or a symlink to one."""
    if folder.name != AUTOMATIONS_ID or folder.is_symlink():
        return False
    try:
        return folder.parent.resolve() != bundled.program_plugins_dir().resolve()
    except OSError:
        return False


def _prior_use(reader: Reader, recorded: Collection[str]) -> bool:
    # Migration 113 mirrors the host's own settings. A same-name standalone plugin
    # switch is separate, even when disabled. Never infer ownership from a mirror alone.
    if AUTOMATIONS_ID in recorded or reader.query_one(
        "SELECT 1 FROM project_plugins WHERE plugin_id = ?"
        " UNION ALL SELECT 1 FROM project_feature_state f WHERE f.feature_id = ?"
        " AND NOT EXISTS (SELECT 1 FROM automation_settings s WHERE s.project_id = f.project_id)"
        " LIMIT 1",
        (AUTOMATIONS_ID, AUTOMATIONS_ID),
    ):
        return True
    # A recorded neighbour such as automations-extra owns its longer prefix, even
    # after removal. The genuine comparison package owns no tables at all.
    prefix = migrations.prefix_of(AUTOMATIONS_ID)
    neighbours = tuple(
        migrations.prefix_of(name) for name in recorded if name.startswith(AUTOMATIONS_ID + "-")
    )
    return any(
        not row["name"].startswith(neighbours)
        for row in reader.query(
            "SELECT lower(name) AS name FROM main.sqlite_schema WHERE lower(name) GLOB ?",
            (prefix + "*",),
        )
    )


def unavailable(
    reader: Reader, recorded: Collection[str], *, external: bool, genuine: Collection[str]
) -> str:
    """A fixed health reason only. No plugin input or database details in the log."""
    try:
        if not external and (AUTOMATIONS_ID not in genuine or not _prior_use(reader, recorded)):
            return ""
    except sqlite3.Error:
        log.error(
            "Automations comparison is unavailable. Check the database before retrying "
            "the ownership check. Existing rules remain under host control."
        )
        return "legacy_unreadable"
    log.error(
        "Automations comparison is unavailable because a previous plugin may own this name "
        "or storage. Back up the database and plugin folders, then arrange a separate "
        "migration. Existing rules remain under host control."
    )
    return "legacy_conflict"
