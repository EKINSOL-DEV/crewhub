"""CL-259 plugins: which project has which plugin switched on. Installed = the folder is in the
release (the
loader knows); switched on = a HUMAN ADMIN turned it on for one project here. No row means off.
The row stays
when it is switched off: the plugin's data stays either way."""

import sqlite3
from collections.abc import Container, Sequence
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    audit,
    intake_open,
    plugin_permissions,
    project_access,
    role_asks,
    settings_store,
)
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import BUILT_IN
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import approval
from crewhub_loops.plugins import fit, intake_guard
from crewhub_loops.timeutil import now_iso

SWITCH = approval("plugin.switch")  # for the write journal
OTHERS_WAIT = (
    "A plugin that does not come with crewhub cannot be switched on while the project roles are on."
    " The owner can turn the roles off in Settings > Features. Then they decide nothing any more,"
    " in any project, and they cannot go on again while such a plugin is on."
)
LEFT_OUT_TOLD = "plugin_left_out"  # meta key: `plugin_left_out:<id>@<version>`, value "1"


def tell_admins_left_out(
    db: Database, bus: Bus | None, plugins: Sequence[tuple[str, str, str]]
) -> None:
    """CL-915: one `plugin.left_out` event for each (id, version, reason) of a plugin the start left
    out: the admins' notification. ONCE per plugin and version, whatever the number of starts; the
    mark and the event are one transaction. A start with nothing new writes nothing."""
    told = {(i, v): f"{LEFT_OUT_TOLD}:{i}@{v}" for i, v, _ in plugins}
    new = [
        p
        for p in plugins
        if db.query_one("SELECT 1 FROM meta WHERE key = ?", (told[p[0], p[1]],)) is None
    ]
    if not new:
        return
    with write_tx(db, bus) as tx:
        for plugin_id, version, reason in new:
            tx.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, '1', ?)",
                (told[plugin_id, version], now_iso()),
            )
            tx.emit(
                "plugin.left_out",
                actor_id="system",
                payload={"pluginId": plugin_id, "version": version, "reason": reason},
            )


def switch_row(reader: Reader, project_id: str, plugin_id: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT * FROM project_plugins WHERE project_id = ? AND plugin_id = ?",
        (project_id, plugin_id),
    )


def gone_but_on(reader: Reader, project_id: str, installed: Container[str]) -> list[str]:
    """The plugins that are on in this project and not here: the folder was taken away, or the
    plugin did not start. An admin can only switch one off. Intake is crewhub's own and has a host
    that checks its switch."""
    rows = reader.query(
        "SELECT plugin_id FROM project_plugins WHERE project_id = ? AND enabled = 1"
        " ORDER BY plugin_id",
        (project_id,),
    )
    ids = [str(row["plugin_id"]) for row in rows]
    return [i for i in ids if i not in installed and i not in BUILT_IN and i != intake_guard.ID]


def state_of(reader: Reader, project_id: str, plugin_id: str) -> tuple[bool, int]:
    """(enabled, revision): revision 0 = never set."""
    row = switch_row(reader, project_id, plugin_id)
    return (False, 0) if row is None else (bool(row["enabled"]), int(row["revision"]))


def _intake_channel(app: AppState, tx: Tx, project: str, enabling: bool) -> Channel | None:
    """A standalone namesake keeps ordinary switches, never the host issuer."""
    item = plugin_permissions._installed(app, intake_guard.ID)
    if not item.reserved_intake and intake_guard.ID not in tx.verified_plugin_storage:
        return None
    reviewed = item.current_review()
    if (
        not item.reserved_intake
        or not item.may_veto
        or reviewed is None
        or reviewed.id != intake_guard.ID
        or reviewed.sdk != 2
        or reviewed.access is None
        or intake_guard.ID not in tx.verified_plugin_storage
        or intake_guard.removed(tx)
        or not intake_guard.intact(tx)
    ):
        raise ApiError("conflict", "Plugin intake needs its verified host and storage")
    if not intake_guard.verified_switch(
        tx, project, channel=reviewed.channel, first_enable=enabling
    ):
        raise ApiError("conflict", "Intake cannot verify the previous switch for this channel")
    return reviewed.channel


def _roles_surely_not_on(tx: Tx) -> bool:
    """Off, or on Log, which refuses nothing: the click on On asks which plugins are on."""
    return project_access.position_or_none(tx) in ("off", "log")


def set_enabled(
    app: AppState,
    slug: str,
    plugin_id: str,
    enabled: bool,
    *,
    revision: int,
    principal: Principal,
    switch: bool = False,
    listens: bool = False,
) -> tuple[bool, int]:
    """A human admin switches `plugin_id` on or off for ONE project. Compare-and-swap on
    `revision` (0 for a
    plugin never switched here); audited `plugins.enable` / `plugins.disable`. Returns (enabled,
    revision). `listens`: a person, signed in on the page, read what this plugin hears and says yes
    in this same request. Only then its audit line holds that word, and only by it a plugin without
    project access hears anything (`plugin_permissions.may_listen`)."""
    actor_id = principal.id
    with write_tx(app.db, app.bus) as tx:
        plugin_permissions.require_person(tx, principal)
        require_human_admin(tx, actor_id)
        if listens:
            plugin_permissions.require_session(tx, principal)
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_active_project(tx, project_id)  # an archived project's settings are frozen

        channel: Channel | None = None

        def review() -> None:
            nonlocal channel
            if plugin_id == intake_guard.ID:
                channel = _intake_channel(app, tx, project_id, enabled)
            current, _ = state_of(tx, project_id, plugin_id)
            if channel is not None and enabled and not current:
                intake_open.require_none()
            plugin_permissions.check_switch(
                app, tx, project_id, plugin_id, enabling=enabled, disabling=current and not enabled
            )
            if enabled and plugin_id not in fit.OURS and not _roles_surely_not_on(tx):
                raise ApiError("conflict", OTHERS_WAIT)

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
        if switch:  # by the one switch of a feature
            role_asks.ask(tx, actor_id, "project.feature_switch", project_id)
        evidence: dict[str, Any] = {"plugin": plugin_id, "revision": new_revision}
        if (
            enabled
            and listens
            and plugin_permissions.asks_to_listen(plugin_permissions._installed(app, plugin_id))
        ):
            evidence["listens"] = True
        audit.record(
            tx,
            actor_id=actor_id,
            action="plugins.enable" if enabled else "plugins.disable",
            target_id=project_id,
            evidence=evidence,
            transition=intake_guard.issuer(channel) if channel is not None else None,
            outcome="enabled" if enabled else "disabled",
        )
        if channel is not None and not intake_guard.verified_switch(
            tx, project_id, channel=channel, enabled=enabled
        ):
            raise ApiError("conflict", "Intake could not verify the switch")
        if channel is not None:
            from crewhub_loops.domain import lead_triage  # it reads the switch here

            lead_triage.follow(tx, project_id, actor_id=actor_id, trigger="intake", action=SWITCH)
    if enabled:  # saved: a check that stood still is asked again (`plugin_vetoes`)
        item = plugin_permissions._installed(app, plugin_id)
        for watch in (item.watch, item.required_watch):
            if watch is not None:
                watch.again()
    return enabled, new_revision
