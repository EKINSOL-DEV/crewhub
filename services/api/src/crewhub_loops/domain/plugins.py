"""CL-259 plugins: which project has which plugin switched on. Installed = the folder is in the
release (the
loader knows); switched on = a HUMAN ADMIN turned it on for one project here. No row means off.
The row stays
when it is switched off: the plugin's data stays either way."""

import sqlite3
from typing import Any

from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import audit, plugin_permissions, settings_store
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso


def switch_row(reader: Reader, project_id: str, plugin_id: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT * FROM project_plugins WHERE project_id = ? AND plugin_id = ?",
        (project_id, plugin_id),
    )


def state_of(reader: Reader, project_id: str, plugin_id: str) -> tuple[bool, int]:
    """(enabled, revision): revision 0 = never set."""
    row = switch_row(reader, project_id, plugin_id)
    return (False, 0) if row is None else (bool(row["enabled"]), int(row["revision"]))


def set_enabled(
    app: AppState,
    slug: str,
    plugin_id: str,
    enabled: bool,
    *,
    revision: int,
    principal: Principal,
) -> tuple[bool, int]:
    """A human admin switches `plugin_id` on or off for ONE project. Compare-and-swap on
    `revision` (0 for a
    plugin never switched here); audited `plugins.enable` / `plugins.disable`. Returns (enabled,
    revision)."""
    actor_id = principal.id
    with write_tx(app.db, app.bus) as tx:
        plugin_permissions.require_session(tx, principal)
        require_human_admin(tx, actor_id)
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_active_project(tx, project_id)  # an archived project's settings are frozen

        def review() -> None:
            current, _ = state_of(tx, project_id, plugin_id)
            plugin_permissions.check_switch(
                app, tx, project_id, plugin_id, enabling=enabled, disabling=current and not enabled
            )

        new_revision = settings_store.cas_write(
            tx,
            "project_plugins",
            {"project_id": project_id, "plugin_id": plugin_id},
            int(enabled),
            expected=revision,
            actor_id=actor_id,
            now=now_iso(),
            conflict="The plugin was switched by someone else",
            before_write=review,
        )
        evidence: dict[str, Any] = {"plugin": plugin_id, "revision": new_revision}
        audit.record(
            tx,
            actor_id=actor_id,
            action="plugins.enable" if enabled else "plugins.disable",
            target_id=project_id,
            evidence=evidence,
            outcome="enabled" if enabled else "disabled",
        )
        return enabled, new_revision
