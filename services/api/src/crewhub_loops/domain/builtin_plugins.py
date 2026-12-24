"""CL-859: what became of the plugin behind a built-in feature (`plugins/bundled.py`).

The loader says it once, at the start (`registry.builtins`, `registry.left_out`); a removal an admin
recorded since then is read from the database, because it counts at once for what the feature sends
and writes. The package itself comes or goes at the next start: `pending` says so."""

from collections.abc import Mapping
from dataclasses import dataclass, replace

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    audit,
    automation_decider,
    lifecycle,
    plugin_answers,
    plugin_permissions,
)
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import new_id
from crewhub_loops.plugins import bundled
from crewhub_loops.plugins.bundled import BUNDLED_BUILT_INS
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import PluginRegistry, plugins_dir, read_manifest
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

# the ones an admin may remove; the other two do work that has no other owner yet
REMOVABLE = frozenset({"release-report", "watchdog-nudge"})


@dataclass(frozen=True)
class Builtin:
    """`state`: `ok`, `removed` (`reason` is the admin's own words), `unavailable` (it failed in its
    own code; `reason` is the loader's word) or `left_out` (`reason` is one of `fit.LeftOut`)."""

    id: str
    state: str
    reason: str = ""
    removed_by: str = ""
    removed_at: str = ""
    revision: int = 0  # of the last removal; 0 = never removed
    pending: str | None = None  # `removal` or `restore`: recorded, and waiting for the next start


def builtins(reader: Reader, registry: PluginRegistry) -> dict[str, Builtin]:
    """Every built-in there is something to say about, by id. One that is not shipped here and was
    never removed has no entry."""
    out = {
        b.id: Builtin(b.id, b.state, b.reason, b.removed_by, b.removed_at)
        for b in registry.builtins
    }
    for p in registry.left_out:
        if p.id in BUNDLED_BUILT_INS:
            out[p.id] = Builtin(p.id, "left_out", p.reason)
    for row in reader.query(
        "SELECT plugin_id, removed_by, removed_at, reason, revision, restored_at"
        " FROM bundled_removals b WHERE revision ="
        " (SELECT MAX(revision) FROM bundled_removals WHERE plugin_id = b.plugin_id)"
    ):
        plugin_id, revision = str(row["plugin_id"]), int(row["revision"])
        at_start = out.get(plugin_id)
        was_removed = at_start is not None and at_start.state == "removed"
        if row["restored_at"] is None:
            out[plugin_id] = Builtin(
                plugin_id,
                "removed",
                str(row["reason"]),
                str(row["removed_by"]),
                str(row["removed_at"]),
                revision,
                None if was_removed else "removal",
            )
        elif was_removed:
            out[plugin_id] = Builtin(plugin_id, "removed", revision=revision, pending="restore")
        elif at_start is not None:
            out[plugin_id] = replace(at_start, revision=revision)
        else:  # restored, and this start did not find it
            out[plugin_id] = Builtin(plugin_id, "unavailable", "bundled_missing", revision=revision)
    return out


def package_problem(settings: Settings, plugin_id: str) -> str | None:
    """Why the next start could not load this built-in, or None. Reads the package; no plugin code
    runs."""
    root = bundled.trusted_root()
    if root is None:
        return "bundled_missing"
    try:
        manifest = read_manifest(root / plugin_id)
    except PluginError as exc:
        return exc.reason
    if not bundled.is_bundled(root / plugin_id, manifest):
        return "bundled_changed"
    # a start reads the plugins folder of the settings; one that is not the program's own never
    # holds the genuine package, and when the plugin decides its work would wait without it
    decides = {
        plugin_answers.NUDGES: settings.builtin_nudges_decide,
        plugin_answers.REPORTS: settings.builtin_report_decides,
    }
    if decides.get(plugin_id) == "on" and not bundled.same_folder(plugins_dir(settings), root):
        return "bundled_missing"
    return None


def set_removed(
    app: AppState,
    plugin_id: str,
    removed: bool,
    *,
    reason: str,
    revision: int,
    principal: Principal,
) -> None:
    """An admin, signed in here, removes a built-in plugin for the whole installation or restores
    it. Never a key and never an agent. Compare-and-swap on `revision`; audited. The project
    switches stay as they are. What the feature sends and writes stops at once
    (`domain/nudge_switch.py`, `reports.publication_facts`); the package goes or comes back at the
    next start (`plugins/bundled.py`)."""
    if plugin_id not in REMOVABLE:
        raise ApiError("not_found", "No such built-in plugin can be removed")
    # reads files, so before the transaction
    problem = None if removed else package_problem(app.settings, plugin_id)
    now = now_iso()
    with write_tx(app.db, app.bus) as tx:
        plugin_permissions.require_session(tx, principal)
        require_human_admin(tx, principal.id)
        last = tx.query_one(
            "SELECT id, revision, restored_at FROM bundled_removals WHERE plugin_id = ?"
            " ORDER BY revision DESC LIMIT 1",
            (plugin_id,),
        )
        current = 0 if last is None else int(last["revision"])
        live = last is not None and last["restored_at"] is None
        if revision != current or live == removed:
            raise ApiError("version_conflict", "The plugin was removed or restored meanwhile")
        if removed:
            current += 1
            tx.execute(
                "INSERT INTO bundled_removals"
                " (id, plugin_id, removed_by, removed_at, reason, revision)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (new_id("brm"), plugin_id, principal.id, now, reason, current),
            )
        else:
            if problem is not None:
                raise ApiError(
                    "conflict", f"This installation cannot start the plugin again ({problem})"
                )
            assert last is not None
            tx.execute(
                "UPDATE bundled_removals SET restored_by = ?, restored_at = ? WHERE id = ?",
                (principal.id, now, last["id"]),
            )
        audit.record(
            tx,
            actor_id=principal.id,
            action="plugins.builtin.remove" if removed else "plugins.builtin.restore",
            target_id=plugin_id,
            evidence={"plugin": plugin_id, "revision": current},
            outcome="removed" if removed else "restored",
        )


def places(services: Mapping[str, object], db: Database, plugin_id: str) -> tuple[InTime, ...]:
    """Where a built-in that decides is asked (`in_time.py`), the writes first; empty for one that
    does not decide."""
    if plugin_id in plugin_answers.FEATURES:
        return plugin_answers.places(plugin_id)
    judge: object = None
    if plugin_id == "automations":
        judge = automation_decider.of(db)
    elif plugin_id == "scheduled-tasks":
        judge = services.get("scheduled_decider")
    else:
        judge = next((lifecycle.of(db, f) for f in lifecycle.FEATURES if f == plugin_id), None)
    place = getattr(judge, "in_time", None)
    return (place,) if isinstance(place, InTime) and getattr(judge, "decides", False) else ()


def try_again(
    app: AppState, registry: PluginRegistry, plugin_id: str, *, principal: Principal
) -> None:
    """An admin, signed in here, lets a built-in be asked again that stays closed because it was too
    late three times. Never a key and never an agent; audited. Only the closing is undone: one that
    is off, removed or did not start is refused. The plugin is not asked by this."""
    opened: list[InTime] = []
    try:
        with write_tx(app.db, app.bus) as tx:
            plugin_permissions.require_session(tx, principal)
            require_human_admin(tx, principal.id)
            found = builtins(tx, registry).get(plugin_id)
            if found is not None and found.state == "ok":
                asked = places(app.services, app.db, plugin_id)
                opened += [place for place in asked if place.reopen()]
            if not opened:
                raise ApiError(
                    "conflict",
                    "This plugin is not paused for late answers",
                    {"reason": "not_paused"},
                )
            audit.record(
                tx,
                actor_id=principal.id,
                action="plugins.builtin.retry",
                target_id=plugin_id,
                evidence={"plugin": plugin_id},
                outcome="reopened",
            )
    except BaseException:
        for place in opened:  # no line in the audit: it stays closed
            place.shut = True
        raise
