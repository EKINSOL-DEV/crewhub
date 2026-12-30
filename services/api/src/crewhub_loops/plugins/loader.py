"""CL-259 plugins: find the plugin folders, check them, call
`register(ctx)`, then migrate and mount the validated plugins.

Called from the lifespan after the links setup. The directory is a setting (`CHL_PLUGINS_DIR`;
default the image's
`/app/plugins`, else the repo's `plugins/`), so a test builds a plugin in `tmp_path`. A bad
manifest, a duplicate
id, an unknown sdk, a folder name that is not the id byte for byte, a symlink in a folder, a
migration that touches
a table that is not the plugin's own: the start stops with ONE plain sentence naming the plugin.
The exception (CL-915, `plugins/fit.py`): a plugin of somebody else that no longer fits this version
is left out, and the server starts."""

import asyncio
import importlib.abc
import importlib.machinery
import importlib.util
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, params
from fastapi.routing import APIRoute
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.plugins import (
    HOOK_API_VERSION,
    PLUGIN_ID,
    SUPPORTED_SDKS,
    PluginManifest,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    intake_mark,
    lifecycle,
    plugin_answers,
    plugin_checks,
    plugin_permissions,
    plugin_status,
    plugin_vetoes,
)
from crewhub_loops.domain.common import strip_control
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID, default_of
from crewhub_loops.domain.plugins import tell_admins_left_out
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import mark_storage
from crewhub_loops.plugins import (
    bundled,
    click,
    fit,
    hook_load,
    intake_guard,
    intake_package,
    lifecycle_setup,
    loader_state,
    migrations,
)
from crewhub_loops.plugins.after_events import EVERY_S, AfterEvents
from crewhub_loops.plugins.context import ContextBase
from crewhub_loops.plugins.errors import PluginError, PluginOwnFailure
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.host_tasks import CORE_ONLY_TASKS, CORE_PLUGIN, CORE_TASKS
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.plugins.source_scan import internal_references
from crewhub_loops.semver import satisfies
from crewhub_loops.settings import Settings

if TYPE_CHECKING:
    from crewhub_loops.domain.feature_enablement import Graph

MAX_MANIFEST_BYTES = 16 * 1024
# CL-889: said of a plugin for an SDK that is gone; the person who reads it may not be its maker
_PORT_IT = (
    ". Its maker has to move it to sdk 2, which is more than changing the number:"
    " docs/plugins.md in the crewhub repository, section 12, says how"
)
# the same of a plugin crewhub ships: an old copy of it was put back
_OUR_COPY = ". It comes with crewhub: put back the folder of this version"
EMPTY_FOLDER = (
    "plugins: the folder %s is empty, so crewhub starts without it. Put back what belongs in it and"
    " start crewhub again, or remove the folder"
)
log = logging.getLogger(__name__)


def plugins_dir(settings: Settings) -> Path:
    if settings.plugins_dir != Path():
        return settings.plugins_dir
    return bundled.program_plugins_dir()


@dataclass
class Installed:
    manifest: PluginManifest
    folder: Path
    version_applied: int = 0
    context: ContextBase | None = None
    permission_policy: plugin_permissions.PluginPolicy | None = None
    # Core alone may reserve one specific loaded context for vetoes. No production
    # context is admitted until the trusted-provider path is wired.
    guard_owner: Sdk2Context | None = field(default=None, repr=False)

    # No production runner is installed. A future host adapter must bound each
    # invocation and terminate it before returning, without sharing the writer.
    guard_dispatch: plugin_permissions.GuardDispatch | None = field(default=None, repr=False)
    # CL-854: the place and the faults of a plugin of somebody else that may check a write; its
    # required checks have their own. Both or neither
    watch: plugin_checks.Watch | None = field(default=None, repr=False)
    required_watch: plugin_checks.Watch | None = field(default=None, repr=False)

    @property
    def reserved_intake(self) -> bool:
        """Only our own package: a plugin of somebody else with this id is left out (CL-915)."""
        return self.manifest.id == "intake" and self.guard_owner is not None

    @property
    def may_veto(self) -> bool:
        return self.context is not None and self.context is self.guard_owner

    def current_review(self) -> ReviewedManifest | None:
        """Only the loader can attest to the reviewed manifest of a still-loaded context."""
        try:
            return loader_state.of(self.context).reviewed if self.context else None
        except KeyError:
            return None  # The loader already discarded this context.

    @staticmethod
    def guard_refused(error: Exception) -> bool:
        return hook_load.guard_refused(error)


@dataclass
class PluginRegistry:
    installed: dict[str, Installed] = field(default_factory=dict)
    timers: list["_Timer"] = field(default_factory=list)  # CL-501 S2: the `ctx.every` timers
    after_events: list[AfterEvents] = field(default_factory=list)  # CL-936: who hears what
    # CL-852 S6: set by `setup_plugins` from the hook loader: runs the registry's `on_unload` undos
    unload_registered: Callable[[], int] | None = None
    progress: hook_load.UnloadProgress = field(default_factory=hook_load.UnloadProgress)
    report_observation: Callable[[], None] | None = None  # S7: the one INFO line at shutdown
    # CL-859 R1a: the health list of the bundled built-ins
    builtins: list["bundled.BuiltinState"] = field(default_factory=list)
    abandoned_timers: list["_WorkerCompletion"] = field(default_factory=list)
    enablement_graph: "Graph | None" = None
    # CL-915: installed here, and not running because they no longer fit this version
    left_out: tuple[fit.LeftOut, ...] = ()
    # Folders with nothing in them. For telling only: such a plugin is gone, never left out
    empty_folders: tuple[str, ...] = ()
    # CL-862: the lifecycle features whose package decides here, and those of them whose package is
    # not in the program's own folder
    deciding_lifecycles: frozenset[str] = frozenset()
    missing_lifecycles: frozenset[str] = frozenset()
    judges: Mapping[lifecycle.Feature, lifecycle.Decider] = field(default_factory=dict)
    hand_over: lifecycle_setup.HandOver | None = None  # what became of `CHL_LIFECYCLE_DECIDER`

    def list(self) -> list[Installed]:
        return [self.installed[k] for k in sorted(self.installed)]

    def get(self, plugin_id: str) -> Installed | None:
        return self.installed.get(plugin_id)


def read_manifest(folder: Path) -> PluginManifest:
    """`plugin.json` of one folder, checked. The folder name is the id, byte for byte. A manifest
    that does not fit this server's versions is a refusal here too (`_read_checked`)."""
    manifest, misfit = _read_checked(folder)
    if misfit is not None:
        raise misfit.error
    return manifest


def _read_checked(folder: Path) -> tuple[PluginManifest, fit.Misfit | None]:
    """The manifest, and why it does not fit this server's SDK or hook API (None: it fits). Those
    two are answers, not refusals: `fit.left_out` decides whether the plugin is left out or stops
    the start (CL-915). Everything else is refused here."""
    name = folder.name
    misfit: fit.Misfit | None = None
    if PLUGIN_ID.fullmatch(name) is None:
        raise PluginError(
            f"plugin folder {name!r}: the id is 2 to 24 lower-case letters, digits and hyphens",
            reason="invalid_folder_name",
            plugin=name,
        )
    if folder.is_symlink():  # before anything inside it is read
        raise PluginError(
            f"plugin {name}: a plugin folder is a real folder, not a symlink",
            reason="symlink",
            plugin=name,
        )
    path = folder / "plugin.json"
    try:
        raw = path.read_bytes()
    except OSError:
        raise PluginError(
            f"plugin {name}: there is no plugin.json", reason="missing_manifest", plugin=name
        ) from None
    if len(raw) > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin {name}: plugin.json is over {MAX_MANIFEST_BYTES // 1024} KiB",
            reason="invalid_manifest",
            plugin=name,
        )
    try:
        manifest = PluginManifest.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as exc:
        detail = (
            "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
            if isinstance(exc, ValidationError)
            else "it is not JSON"
        )
        raise PluginError(
            f"plugin {name}: plugin.json is not valid ({detail})",
            reason="invalid_manifest",
            plugin=name,
        ) from None
    if manifest.id != name:
        raise PluginError(
            f"plugin {name}: plugin.json says id {manifest.id!r}:"
            " the folder name and the id are the same, byte for byte",
            reason="invalid_manifest",
            plugin=name,
        )
    if manifest.sdk not in SUPPORTED_SDKS:
        advice = _OUR_COPY if name in fit.SHIPPED_PLUGINS else _PORT_IT
        misfit = fit.Misfit(
            "sdk_version",
            PluginError(
                f"plugin {name}: it is made for sdk {manifest.sdk},"
                f" this server speaks sdk {' and '.join(str(v) for v in SUPPORTED_SDKS)}"
                + (advice if manifest.sdk < min(SUPPORTED_SDKS) else ""),
                reason="invalid_manifest",
                plugin=name,
            ),
        )
    else:
        misfit = _check_fields(manifest)
    # after the misfit: another server's plugin may ask for an action this one does not know
    if manifest.access is not None and misfit is None:
        if manifest.id in bundled.BUNDLED_BUILT_INS and (
            manifest.id not in fit.NOT_OURS_IS_LEFT_OUT or bundled.is_bundled(folder, manifest)
        ):  # somebody else's under such a name is left out below
            raise PluginError(
                f"plugin {name}: a built-in has its own switch",
                reason="invalid_manifest",
                plugin=name,
            )
        try:
            plugin_permissions.AccessRequest.declared("manifest", ReviewedManifest.of(manifest))
        except ValueError:
            raise PluginError(
                f"plugin {name}: invalid project access declaration",
                reason="invalid_manifest",
                plugin=name,
            ) from None
        wanted = plugin_vetoes.not_allowed(ReviewedManifest.of(manifest))
        if wanted is not None:
            misfit = fit.Misfit(
                "check_not_allowed",
                PluginError(
                    f"plugin {name}: it wants to check {wanted}, and a plugin may not check that",
                    reason="invalid_manifest",
                    plugin=name,
                ),
            )
    if name == CORE_PLUGIN:
        raise PluginError(
            f"plugin {name}: this id is the core's own", reason="invalid_manifest", plugin=name
        )
    if any(p.is_symlink() for p in folder.rglob("*")):
        raise PluginError(
            f"plugin {name}: a plugin folder holds no symlink", reason="symlink", plugin=name
        )
    return manifest, misfit


def _check_fields(manifest: PluginManifest) -> fit.Misfit | None:
    """The rules of a manifest whose SDK this server speaks. A hook range that excludes this server
    is returned, and read FIRST: the other fields of such a plugin are for the server it was made
    for, which may know commands, host tasks or secrets this one does not. The rest is refused."""
    name = manifest.id
    misfit = _hook_misfit(manifest)
    if misfit is not None:
        return misfit
    _check_sdk2_manifest(manifest)
    for wanted in manifest.host_tasks:
        if wanted not in CORE_TASKS or wanted in CORE_ONLY_TASKS:
            raise PluginError(
                f"plugin {name}: it declares the host task {wanted!r},"
                " which this server does not know",
                reason="invalid_manifest",
                plugin=name,
            )
    return None


def _hook_misfit(manifest: PluginManifest) -> fit.Misfit | None:
    """A hook API range that excludes this server. No range at all is refused later."""
    wanted = manifest.requires.hooks
    if wanted is None or satisfies(HOOK_API_VERSION, wanted):
        return None
    return fit.Misfit(
        "hook_version",
        PluginError(
            f"plugin {manifest.id}: it needs the hook API {wanted},"
            f" this server has {HOOK_API_VERSION}",
            reason="invalid_manifest",
            plugin=manifest.id,
        ),
    )


def _check_sdk2_manifest(manifest: PluginManifest) -> None:
    """CL-852: an SDK 2 plugin declares no secrets, hosts or installation-wide routes yet, so a
    manifest that declares them is refused (it could never use them), and it must say which hook API
    it needs (`_hook_misfit` judged the range). CL-858: it MAY declare host tasks and commands; the
    rule for them (unique names, the closed table of commands, host tasks and `host_task.ask`
    together) is the hook registry's own, applied here by `refuse_bad_capabilities`. A host task's
    name is checked against the core's closed list in `_check_fields`."""
    name = manifest.id
    if manifest.secrets or manifest.hosts or manifest.installation_wide:
        raise PluginError(
            f"plugin {name}: an sdk 2 plugin declares no secrets, hosts or"
            " installation-wide routes yet",
            reason="invalid_manifest",
            plugin=name,
        )
    hook_load.refuse_bad_capabilities(manifest)  # the registry's ONE rule, at the manifest
    if manifest.requires.hooks is None:
        raise PluginError(
            f"plugin {name}: an sdk 2 plugin says which hook API it needs (requires.hooks)",
            reason="hooks_invalid",
            plugin=name,
        )


class Found(list[tuple[Path, PluginManifest]]):
    """What `discover_plugins` found, with ONE verdict on which of it is a genuine bundled built-in
    (CL-859 R1a): decided once here, and every later step (admission, isolation, health) uses this
    answer, never a second reading of the package.

    `without_migrations`: the genuine ones whose package brings no migration, the only plugins an
    overlap of table prefixes can spare (`_refuse_overlap`).

    `misfits`: what reading found of a manifest's SDK and hook API (CL-915).

    `intake_storage`: the folder holds our own Intake, which is storage only: no manifest, no code
    (CL-855). It is not in this list, so it has no switch, no route and no catalogue entry.

    `foreign`: folders with a name of `fit.NOT_OURS_IS_LEFT_OUT` that are not the genuine package.
    They are left out (`leave_out`) and never run. `strange`: the files that do not belong in one
    of these that is ours.

    `empty`: the names of folders with nothing in them. There is no plugin in such a folder, so
    for everything else it is as if the folder were not there. One of ours that can hold a rule is
    never here: that one stops the start (`fit.STARTS_WITHOUT`)."""

    genuine: frozenset[str] = frozenset()
    without_migrations: frozenset[str] = frozenset()
    misfits: Mapping[str, fit.Misfit] = MappingProxyType({})
    intake_storage: bool = False
    foreign: frozenset[str] = frozenset()
    strange: Mapping[str, tuple[str, ...]] = MappingProxyType({})
    empty: tuple[str, ...] = ()

    def take_out(self, ids: Collection[str]) -> None:
        self[:] = [(f, m) for f, m in self if m.id not in ids]


def empty_and_needed(folder: Path) -> str:
    return (
        f"plugin {folder.name}: its folder {strip_control(str(folder))} is empty. It came with"
        " crewhub and can hold rules, so crewhub does not start without it."
        " Put back this folder from the same version of crewhub and start again"
    )


def _is_empty(folder: Path) -> bool:
    """Whether this real folder holds nothing at all: a hidden file or an empty folder in it counts
    as something. One that cannot be read is not called empty."""
    try:
        return not folder.is_symlink() and next(folder.iterdir(), None) is None
    except OSError:
        return False


def discover_plugins(directory: Path, removed: Collection[str] = ()) -> Found:
    """`removed`: the bundled built-ins an admin removed on purpose (CL-859 §1.5). Their folder,
    when it is there, is not read at all (a removed package may be broken and the start stays
    clean); the package stays on disk.

    A plugin that does not fit this version is in the answer, and `leave_out` judges it: no caller
    may load what this returns without it."""
    if not directory.is_dir():
        return Found()
    found = Found()
    seen: dict[str, Path] = {}
    misfits: dict[str, fit.Misfit] = {}
    for folder in sorted(
        p
        for p in directory.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_")) and p.name not in removed
    ):
        if _is_empty(folder):
            if folder.name in fit.OURS - fit.STARTS_WITHOUT.keys():
                raise PluginError(
                    empty_and_needed(folder), reason="empty_folder", plugin=folder.name
                )
            found.empty += (folder.name,)
            continue
        if intake_guard.storage_only(folder):
            found.intake_storage = True
            continue
        manifest, misfit = _read_checked(folder)
        if manifest.id in seen:
            raise PluginError(
                f"plugin {manifest.id}: two folders hold it"
                f" ({seen[manifest.id].name} and {folder.name})",
                reason="duplicate_id",
                plugin=folder.name,
            )
        seen[manifest.id] = folder
        found.append((folder, manifest))
        if misfit is not None:
            misfits[manifest.id] = misfit
    found.misfits = misfits
    found.genuine = frozenset(m.id for f, m in found if bundled.is_bundled(f, m))
    found.without_migrations = frozenset(
        m.id for f, m in found if m.id in found.genuine and not _brings_migrations(f)
    )
    _refuse_overlap([m.id for _, m in found], found.without_migrations)
    found.foreign = frozenset(
        m.id for _, m in found if m.id in fit.NOT_OURS_IS_LEFT_OUT - found.genuine
    )
    found.strange = {
        m.id: names
        for f, m in found
        if m.id in found.foreign and (names := bundled.strange_files(f, m))
    }
    # any other changed built-in stops the start here, before anything is served from its folder
    fit.refuse_reserved(
        m.id
        for _, m in found
        if m.id in fit.SHIPPED_PLUGINS and m.id not in found.genuine | found.foreign
    )
    return found


def leave_out(found: Found, recorded: Collection[str]) -> tuple[fit.LeftOut, ...]:
    """CL-915: take every plugin of somebody else that no longer fits out of `found` and return
    them; refuse the start when one of ours does not fit. `recorded`: the ids with a
    `plugin_schema` row. The one exemption from the reserved ids is a genuine bundled built-in
    (`plugins/bundled.py`: the closed list of two names, the program's own folder, the reviewed
    inventory). Our own Intake counts as recorded from its first start on: a plugin of somebody
    else may not own its tables."""
    if found.intake_storage:
        recorded = {*recorded, intake_guard.ID}
    out = fit.left_out(
        [m for _, m in found],
        found.misfits,
        genuine=found.genuine,
        recorded=recorded,
        without_migrations=found.without_migrations,
        foreign=found.foreign,
        strange=found.strange,
    )
    found.take_out({p.id for p in out})
    return out


# What does not run when our own package of this name is left out: the setting that lets it decide,
# the value for that, and the words for the log. With every other value the server does the work.
_NEEDED_BY = {
    "automations": ("automations_plugin", "on", "no automation rule runs"),
    "deploy": ("lifecycle_decider", "plugin", "no new deploy starts, one under way goes on"),
    "milestones": (
        "lifecycle_decider",
        "plugin",
        "no milestone is made, filled, edited or handed off;"
        " taking tickets out and cancelling go on",
    ),
    "release-report": ("builtin_report_decides", "on", "release reports wait"),
    "releases": ("lifecycle_decider", "plugin", "no new release starts, one under way goes on"),
    "scheduled-tasks": ("scheduled_decider", "plugin", "no scheduled task starts a new run"),
    "watchdog-nudge": ("builtin_nudges_decide", "on", "no nudge goes out"),
}
# A server with a plugins folder of its own goes on with its own rules for these (`make_decider`,
# `bundled.missing_lifecycles`).
_OPTIONAL_ELSEWHERE = bundled.LIFECYCLES | {"scheduled-tasks"}


def _tell_not_ours(
    found: Found, directory: Path, settings: Settings, deciding: Collection[str]
) -> None:
    """One line more for a folder in our name that is not our package: which folder, what is wrong
    with it, and what does not run now. `deciding`: the lifecycle packages that decide already; the
    setting alone does not say so (`lifecycle_setup.hand_over`)."""
    elsewhere = not bundled.same_folder(directory, bundled.program_plugins_dir())
    for plugin_id in sorted(found.foreign):
        setting, value, stops = _NEEDED_BY[plugin_id]
        needed = getattr(settings, setting) == value
        if plugin_id in bundled.LIFECYCLES and plugin_id not in deciding:
            needed = False
        if elsewhere and plugin_id in _OPTIONAL_ELSEWHERE:
            needed = False
        names = found.strange.get(plugin_id, ())
        log.error(
            "plugin %s: the folder %s %s, so nothing in it runs on the server. %s",
            plugin_id,
            directory / plugin_id,
            fit.what_is_strange(plugin_id, names)
            if names
            else "is not crewhub's own, unchanged package of this version",
            f"CHL_{setting.upper()} is {value} and needs it: {stops}"
            if needed
            else "crewhub does this work without it, so nothing else stops",
        )


def judge(
    directory: Path, removed: Collection[str], recorded: Collection[str]
) -> tuple[Found, tuple[fit.LeftOut, ...]]:
    """Everything the start decides from the folders and the kept rows alone: which plugins load and
    which are left out, or the `PluginError` that stops it. No plugin code runs. The start and the
    check before an update (`plugins/check.py`) both ask this, so they give one answer."""
    found = discover_plugins(directory, removed)
    bundled.require_present([m.id for _, m in found], removed)  # L5, dormant until R2
    return found, leave_out(found, recorded)


def refuse_unloadable(found: Found, removed: Collection[str]) -> None:
    """What the start refuses later on, while it loads, and what can be seen without running a
    plugin: no `plugin.py`, one that names the server's internals, plugins that need each
    other in a cycle. For the check before an update; the start asks the same functions itself."""
    for folder, manifest in found:
        _refuse_source(manifest, folder / "plugin.py")
    hook_load.refuse_cycle([m for _, m in found], {m.id for _, m in found}, removed)


def _brings_migrations(folder: Path) -> bool:
    """Whether a package holds anything in `migrations/`. Fails closed: a folder that cannot be
    read, or an entry the runner would refuse, counts as migrations. Not `glob`, which can hide a
    read error."""
    try:
        with os.scandir(folder / "migrations") as entries:
            return next(entries, None) is not None
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _refuse_overlap(ids: list[str], spared: Collection[str] = ()) -> None:
    """`demo` owns `p_demo_...`, which would also be `demo-other`'s `p_demo_other_...`: refuse the
    start, before anything is migrated or imported.

    `spared`: the genuine bundled built-ins without tables. A name this program chose must not stop
    an installation whose own plugin was there first, and such a built-in has no table to protect.
    Every other pair is refused, with or without tables: the prefix is also what `ctx.write()` may
    write to, so a plugin without tables could write its neighbour's."""
    for n, one in enumerate(ids):
        for other in ids[n + 1 :]:
            if one in spared or other in spared:
                continue
            if migrations.prefixes_overlap(one, other):
                a, b = sorted((one, other), key=len)  # the shorter prefix is the one that owns
                raise PluginError(
                    f"plugins {a} and {b}: the table names of {a} ({migrations.prefix_of(a)}...)"
                    f" would include those of {b} ({migrations.prefix_of(b)}...): rename one",
                    reason="prefix_overlap",
                    plugin=b,
                )


def _enforced(plugin_id: str, title: str) -> params.Depends:
    """The router dependency of every plugin route: a signed-in PERSON (an agent key and the
    builder key are refused), and when the path names a project (`{slug}`) or a ticket (`{ref}`)
    the plugin must be ON there."""

    def dependency(
        request: Request,
        person: Annotated[Principal, Depends(require_human)],
        now: Annotated[click.Click, Depends(click.keep, scope="function")],
    ) -> None:
        path = request.path_params
        state: AppState = request.app.state.chl
        projects: list[str] = []
        try:
            if "slug" in path:
                projects.append(str(get_project(state.db, str(path["slug"]))["id"]))
            if "ref" in path:  # resolved from the ticket, here; a route with BOTH checks both
                projects.append(str(get_ticket(state.db, str(path["ref"]))["project_id"]))
        except ApiError:
            raise  # a project or ticket that is not there: the 404 it always gave
        except Exception as exc:  # noqa: BLE001
            _warn_once(plugin_id, type(exc).__name__)
            projects = [""]  # unreadable: refused like an off switch, never a 500
        for pid in projects:
            result = _route_state(state, pid, plugin_id) if pid else "off"
            if result == "on":
                continue
            if result == "denied":
                message = (
                    f"Access to the {title} plugin for this project was revoked"
                    " or has not yet been approved."
                )
            elif result == "missing_access":
                message = (
                    f"This version of the {title} plugin no longer declares project access."
                    " Ask an admin to restore a version that does."
                )
            elif result == "requirement":
                message = (
                    f"A feature required by the {title} plugin is off or unavailable"
                    " in this project."
                )
            else:
                message = (
                    f"The {title} plugin is off for this project:"
                    " an admin switches it on in Settings > Plugins"
                )
            raise ApiError("plugin_off", message, status=409)
        now.who, now.plugin, now.projects = person.id, plugin_id, tuple(projects)
        now.method = request.method
        now.path = str(request.scope["route"].path).removeprefix(f"/api/plugins/{plugin_id}")

    depends: params.Depends = Depends(dependency)
    return depends


_WARNED: set[tuple[str, str]] = set()


def _warn_once(plugin_id: str, kind: str) -> None:
    if (plugin_id, kind) not in _WARNED:
        _WARNED.add((plugin_id, kind))
        log.warning("plugin %s: its project switch could not be read (%s)", plugin_id, kind)


def _switched_on(state: AppState, project_id: str, plugin_id: str) -> bool:
    return _route_state(state, project_id, plugin_id) == "on"


switched_on = _switched_on  # what a plugin's own routes ask, for who only wants to know


def _route_state(
    state: AppState, project_id: str, plugin_id: str
) -> Literal["on", "off", "denied", "missing_access", "requirement"]:
    """CL-852 (S3): the project switch. The OLD row decides (`feature_states.plugin_switch`) until
    the step that moves authority to the store; the mirror is compared and a drift is logged. A
    state that cannot be read is off: the route answers 409 `plugin_off`, never "on"."""
    try:
        if plugin_id in bundled.BUNDLED_BUILT_INS:  # CL-859 R1a: the built-in's own switch
            found = state.feature_states.get(state.db, project_id, plugin_id)
            enabled = found.enabled if found is not None else default_of(plugin_id)
            return "on" if enabled else "off"
        found = state.feature_states.plugin_switch(state.db, project_id, plugin_id)
        if found is None or not found.enabled:
            return "off"
        with state.db.reading() as reader:
            try:
                plugin_permissions.require_route_access(state, reader, project_id, plugin_id)
            except plugin_permissions.MissingAccessError:
                return "missing_access"
            except plugin_permissions.UnavailableRequirementError:
                return "requirement"
            except ApiError as exc:
                return "denied" if exc.code == "forbidden" else "off"
    except ApiError:
        return "off"
    except Exception as exc:  # noqa: BLE001
        _warn_once(plugin_id, type(exc).__name__)
        return "off"
    return "on"


def _refuse_routes_without_a_project(
    manifest: PluginManifest | ReviewedManifest, router: APIRouter
) -> None:
    """Every route must name a project or ticket so its project switch is enforced."""
    prefix = router.prefix
    for route in router.routes:
        path = getattr(route, "path", "")
        local = path[len(prefix) :] if path.startswith(prefix) else path
        if "{slug}" in path or "{ref}" in path:
            continue
        raise PluginError(
            f"plugin {manifest.id}: the route {local or '/'} names no project ({{slug}}) or"
            f" ticket ({{ref}}). Include the project or ticket in the path",
            reason="route_without_project",
            plugin=manifest.id,
        )


class _PackageSourceOnly(importlib.abc.MetaPathFinder):
    """ONE finder for the life of the process (CL-859 R1a), installed at the loader's start, before
    any plugin is imported: a module whose file lies inside a GENUINE bundled built-in's package
    folder (the entry, a sibling helper, a sub-package; at start, in `register(ctx)`, or imported
    lazily later from a route or a timer) is served by a source-only loader, so no cached bytecode
    of reviewed code is run. A module there that is not plain source (a bare `.pyc`, an extension)
    is refused. Everything outside those folders imports as ever."""

    def __init__(self) -> None:
        self._folders: tuple[Path, ...] = ()

    def set_folders(self, folders: Iterable[Path]) -> None:
        """The validated set of the current start, replacing the last one."""
        self._folders = tuple(f.resolve() for f in folders)

    def find_spec(self, fullname, path=None, target=None):  # type: ignore[no-untyped-def]
        if not self._folders:
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or not spec.origin or spec.origin in ("built-in", "frozen"):
            return None
        try:
            origin = Path(spec.origin).resolve()
        except OSError:
            return None
        if not any(origin.is_relative_to(folder) for folder in self._folders):
            return None
        if not isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            raise ImportError(f"{fullname}: only plain source may run in a bundled built-in")
        spec.loader = _SourceOnly(fullname, spec.origin)
        return spec


_FINDER = _PackageSourceOnly()


def _serve_bundled_from_source(found: "Found") -> None:
    """Install the one finder (once per process) and tell it which package folders are genuine."""
    if _FINDER not in sys.meta_path:
        # just BEFORE the path finder, after the builtin and frozen finders: a module those serve
        # is never shadowed by a helper of a package
        at = next(
            (i for i, f in enumerate(sys.meta_path) if f is importlib.machinery.PathFinder),
            len(sys.meta_path),
        )
        sys.meta_path.insert(at, _FINDER)
    _FINDER.set_folders(f for f, m in found if m.id in found.genuine)


class _SourceOnly(importlib.machinery.SourceFileLoader):
    """Imports from the source bytes it reads, never from a cached `.pyc`: the package hash covers
    the source, so only the source may run (CL-859 R1a)."""

    def get_code(self, fullname: str):  # type: ignore[no-untyped-def]
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)


def _loader(manifest: PluginManifest, folder: Path, path: Path, module_name: str):  # type: ignore[no-untyped-def]
    """A bundled built-in is read again right before it runs (a package that changed since
    discovery stops the start) and imported from source only; every other plugin as ever. Our Git
    too is imported from source only (CL-854): its sum counts the source and not Python's cache."""
    if manifest.id in bundled.TIMER_TASKS:
        return _SourceOnly(module_name, str(path))
    if manifest.id not in bundled.BUNDLED_BUILT_INS:
        return None
    if not bundled.is_bundled(folder, manifest):
        raise PluginError(
            f"plugin {manifest.id}: its package changed while the program started",
            reason="bundled_changed",
            plugin=manifest.id,
        )
    return _SourceOnly(module_name, str(path))


def _refuse_source(manifest: PluginManifest, path: Path) -> None:
    """The refusals of `plugin.py` that need its text only."""
    if not path.is_file():
        raise PluginError(
            f"plugin {manifest.id}: there is no plugin.py",
            reason="missing_plugin_py",
            plugin=manifest.id,
        )
    named = internal_references(path.read_text())
    if named:
        raise PluginError(
            f"plugin {manifest.id}: plugin.py names the server's internals"
            f" ({', '.join(named)}): a plugin uses the public names of ctx only",
            reason="hooks_invalid",
            plugin=manifest.id,
        )


def _load_module(manifest: PluginManifest, folder: Path):  # type: ignore[no-untyped-def]
    path = folder / "plugin.py"
    _refuse_source(manifest, path)
    bundled_one = manifest.id in bundled.BUNDLED_BUILT_INS
    module_name = (
        loader_state.builtin_package(manifest.id)
        if bundled_one
        else loader_state.module_name(manifest.id)
    )
    spec = importlib.util.spec_from_file_location(
        module_name,
        path,
        loader=_loader(manifest, folder, path, module_name),
        # a genuine built-in is its OWN package (its folder is its search path, never `sys.path`)
        submodule_search_locations=[str(folder)] if bundled_one else None,
    )
    if spec is None or spec.loader is None:
        raise PluginError(
            f"plugin {manifest.id}: plugin.py cannot be loaded",
            reason="import_failed",
            plugin=manifest.id,
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - a plugin's own import error stops the start, named
        sys.modules.pop(module_name, None)
        raise PluginOwnFailure(  # CL-859 R1a: the plugin's own import failed (phase b of §1.3)
            f"plugin {manifest.id}: plugin.py failed to import ({type(exc).__name__}: {exc})",
            reason="import_failed",
            plugin=manifest.id,
        ) from None
    if not callable(getattr(module, "register", None)):
        raise PluginError(
            f"plugin {manifest.id}: plugin.py has no register(ctx)",
            reason="no_register",
            plugin=manifest.id,
        )
    return module


# The loader's own reason words (CL-451): what `PluginError.reason` may say in the log. `refused` is
# the default and `migration_refused` what the loader makes of it for a migration.
REASONS = frozenset(
    {
        "refused",
        "migration_refused",
        "duplicate_id",
        "empty_folder",
        "hooks_invalid",
        "import_failed",
        "bundled_changed",
        "bundled_unreadable",
        "invalid_folder_name",
        "invalid_manifest",
        "missing_manifest",
        "missing_plugin_py",
        "no_register",
        "prefix_overlap",
        "reserved_id",
        "register_failed",
        "bundled_missing",
        "route_without_project",
        "sdk_removed",
        "symlink",
    }
)


def _folder_names(directory: Path) -> set[str]:
    """The real folders (no link, no file) of the plugins directory: a refusal names one of them."""
    try:
        return {c.name for c in directory.iterdir() if c.is_dir() and not c.is_symlink()}
    except OSError:
        return set()


def _not_there(registry: PluginRegistry, plugin_id: str, waits: str, switch: str) -> None:
    """The setting says that this package decides, and it is not in the program. The server starts,
    core does not take over, and an admin sees it (`registry.builtins`)."""
    registry.builtins.append(bundled.BuiltinState(plugin_id, "unavailable", "bundled_missing"))
    log.error(
        "built-in plugin %s: not in this program; %s. %s is on and needs it."
        " Put the package back, or set %s back to off, and start the server again",
        plugin_id,
        waits,
        switch,
        switch,
    )


def _recorded(db: Database) -> list[str]:
    """The ids with a `plugin_schema` row. A damaged row without an id says nothing about any
    plugin: it stays where it is, the log names it, and the server starts (CL-941)."""
    rows = db.query("SELECT rowid, plugin_id, version FROM plugin_schema ORDER BY rowid")
    for row in rows:
        if not row["plugin_id"]:
            log.error(
                "plugins: row %s of plugin_schema has no plugin id (schema version %s);"
                " it is not used and stays where it is",
                row["rowid"],
                row["version"],
            )
    return [str(row["plugin_id"]) for row in rows if row["plugin_id"]]


def setup_plugins(app: FastAPI, state: AppState) -> PluginRegistry:
    """Validate every registration before migrating or mounting any plugin."""
    from crewhub_loops.api.security import (
        assert_plain_inclusions,
        assert_route_kinds_known,
        assert_routes_guarded,
    )

    registry = PluginRegistry()
    secrets = SecretStore(state.db, state.bus, state.settings.plugin_secrets_key_file)
    state.services["plugin_secrets"] = secrets
    transport = state.services.get("plugin_http_transport")  # a test's fake network; none in prod
    directory = plugins_dir(state.settings)
    try:
        read = bundled.read_removals(state.db)  # BEFORE the package checks (§1.5)
        removed = read or {}
        decisions_open = (
            read is not None
        )  # unreadable removals: no built-in gets the decision hooks
        # CL-915: judged before anything of a plugin runs. Never added to `absent` below: a left-out
        # plugin may carry the id of a built-in feature, and that feature is there
        found, registry.left_out = judge(
            directory,
            removed.keys(),
            _recorded(state.db),
        )
        registry.empty_folders = found.empty
        for name in found.empty:
            log.error(EMPTY_FOLDER, strip_control(str(directory / name)))
        # only a package that decides already is missed when it is gone
        since = lifecycle_setup.handed_over_since(state.db, state.settings)
        registry.deciding_lifecycles = bundled.LIFECYCLES if since else frozenset()
        registry.missing_lifecycles = registry.deciding_lifecycles & bundled.missing_lifecycles(
            directory, found.genuine
        )
        _serve_bundled_from_source(found)  # before any plugin is imported
        for left in registry.left_out:  # one fixed line for each: it is counted
            log.error("plugin %s: left out (%s)", left.id, left.reason)
        _tell_not_ours(found, directory, state.settings, registry.deciding_lifecycles)
        guards: dict[str, params.Depends] = {}  # the loader's own record of each router's guard
        folders = {m.id: f for f, m in found}
        prepared = hook_load.prepare(
            # Intake is ours and stands in core: it has a rank like every plugin
            manifests=[*(m for _, m in found), intake_package.MANIFEST],
            sdk2=found,
            load_module=_load_module,
            make_context=lambda manifest: _sdk2_context(
                state, secrets, transport, manifest, guards, folders.get(manifest.id)
            ),
            refuse_routes=lambda reviewed, ctx: _refuse_sdk2_routes(reviewed, ctx, guards),
            isolated=found.genuine,  # CL-859 R1a: the one verdict of discovery
            decisions_open=decisions_open,  # W3b: the decision hooks, only when removals were read
            absent=removed.keys() | registry.missing_lifecycles,
            core_decides=bundled.LIFECYCLES - registry.deciding_lifecycles,
        )
        registry.enablement_graph = prepared.graph
        registry.builtins = bundled.builtin_states(found.genuine, removed, prepared.unavailable)
        # never a reason to stop: it says why it is off, and everything else starts
        state.services["intake_storage"] = intake_guard.startup(
            state.db,
            directory,
            conflicting_package=any(intake_guard.claims(p.id) for p in registry.left_out),
        )
        mark = state.services["intake_mark"] = intake_mark.Mark(state.db)
        if not mark.start():
            mark_storage(state.db, intake_guard.ID, verified=False)
            state.services["intake_storage"] = "unavailable"
        for folder, manifest in prepared.ordered:  # only now does an SDK 2 plugin touch the DB
            if manifest.id in found.without_migrations:
                _keep_tables(registry, manifest, folder)
            else:
                _migrate_sdk2(state, registry, manifest, folder)
        for _, manifest in prepared.ordered:  # and only when every migration went through
            _mount_sdk2(app, registry, manifest, prepared.contexts[manifest.id])

        def load_ours(manifest: PluginManifest, module: ModuleType) -> Sdk2Context:
            context = _sdk2_context(state, secrets, transport, manifest, guards)
            hook_load.collect(manifest, module, context, 0)
            return context

        intake_package.bind(
            state,
            registry,
            load_ours,
            lambda context: _mount_sdk2(app, registry, intake_package.MANIFEST, context),
        )
        hook_load.activate(
            prepared, services=state.services, db=state.db, states=state.feature_states
        )
        registry.after_events = hook_load.after_events(
            state.services,
            state.db,
            state.feature_states,
            lambda project, plugin: _switched_on(state, project, plugin),
        )
        for hearer in registry.after_events:
            hearer.begin()
        # only a plugin that runs has words: one that is left out, removed or gone brings none
        plugin_status.declare(state.db, [item.manifest for item in registry.list()])
        mode = state.settings.automations_plugin
        # a left-out folder of that name is told, and its events wait: as after a removal
        known = {b.id for b in registry.builtins} | {p.id for p in registry.left_out}
        if mode == "on" and AUTOMATIONS_ID not in known:
            _not_there(
                registry,
                AUTOMATIONS_ID,
                "no automation rule runs, its events wait",
                "CHL_AUTOMATIONS_PLUGIN",
            )
        nudges = state.settings.builtin_nudges_decide
        if nudges == "on" and plugin_answers.NUDGES not in known:
            _not_there(
                registry,
                plugin_answers.NUDGES,
                "NOBODY IS NUDGED, no agent is woken",
                "CHL_BUILTIN_NUDGES_DECIDE",
            )
        reports = state.settings.builtin_report_decides
        if reports == "on" and plugin_answers.REPORTS not in known:
            _not_there(
                registry,
                plugin_answers.REPORTS,
                "no release report is written, it waits",
                "CHL_BUILTIN_REPORT_DECIDES",
            )
        hook_load.install_automations(state.services, state.db, state.feature_states, mode)
        registry.hand_over = hook_load.hand_over_lifecycles(
            state.services,
            state.db,
            state.settings,
            since,
            lifecycle.unavailable_features({"plugins": registry}),
        )
        if registry.hand_over is not None and registry.hand_over.since is not None:
            registry.deciding_lifecycles = bundled.LIFECYCLES
        registry.judges = hook_load.install_lifecycles(
            state.services,
            state.db,
            state.feature_states,
            lifecycle_setup.modes(state.settings, handed_over=bool(registry.deciding_lifecycles)),
            lifecycle.unavailable_features({"plugins": registry}),
        )
    except PluginError as exc:
        # CL-262, CL-450: the log says which plugin stopped the start, a fixed reason word set by
        # our own code and the class; the sentence stays out (a migration error embeds the text
        # of the error behind it)
        # CL-451: a plugin's own register() can raise PluginError(reason=<its text>,
        # plugin=<its text>), so the two values are checked before they reach the log: a reason
        # that is not one of the loader's fixed words is `register_failed`, and the plugin is the
        # folder being loaded
        reason = exc.reason if exc.reason in REASONS else "register_failed"
        plugin = exc.plugin if exc.plugin in _folder_names(directory) else ""
        log.error(
            "plugin %s: %s (%s)",
            plugin or "(the plugin folders)",
            reason,
            type(exc).__name__,
        )
        if reason == "empty_folder" and plugin and _is_empty(directory / plugin):
            log.error("%s", empty_and_needed(directory / plugin))  # our own words, not `exc`'s
        raise
    bundled.report_shipped(directory, found.genuine, removed, prepared.unavailable)
    log.info(
        "plugins: %d loaded from %s (%s)",
        len(registry.installed),
        directory,
        ", ".join(sorted(registry.installed)) or "none",
    )
    state.services["plugins"] = registry
    plugin_vetoes.install(state, registry)
    registry.unload_registered = hook_load.unloader(state.services, registry.progress)
    registry.report_observation = hook_load.report_observer(state.services)
    assert_plain_inclusions(app)  # CL-610.19: also for a router a plugin included in its own
    assert_routes_guarded(app)  # the boot check holds for what a plugin added too
    assert_route_kinds_known(app)  # CL-615: and only route kinds the checks judge
    try:  # after the last refusal: only a server that starts tells the admins (CL-915)
        tell_admins_left_out(
            state.db, state.bus, [(p.id, p.version, p.reason) for p in registry.left_out]
        )
    except Exception as exc:  # noqa: BLE001 - a notice never stops the start; the lines are above
        log.warning("plugins: the left-out notice failed (%s)", type(exc).__name__)
    return registry


def _migrate(state: AppState, manifest: PluginManifest, folder: Path) -> tuple[Installed, int]:
    """One plugin's own migrations: the `Installed` record with the schema
    version now applied, and the version it had before. A refusal from the migrations is named
    after the plugin, with the loader's reason word."""
    installed = Installed(manifest, folder)
    row = state.db.query_one(
        "SELECT version FROM plugin_schema WHERE plugin_id = ?", (manifest.id,)
    )
    before = int(row["version"]) if row is not None else 0
    try:
        installed.version_applied = migrations.apply(state.db, manifest.id, folder)
    except PluginError as exc:
        if exc.reason == "refused":  # nothing more specific was set: it came from the migrations
            exc.reason = "migration_refused"
        exc.plugin = exc.plugin or manifest.id
        raise
    return installed, before


def _migrate_sdk2(
    state: AppState, registry: PluginRegistry, manifest: PluginManifest, folder: Path
) -> None:
    installed, before = _migrate(state, manifest, folder)
    registry.installed[manifest.id] = installed
    log.info(
        "plugin %s: loaded (sdk 2), version %s, schema version %d, %d migration(s) applied now",
        manifest.id,
        manifest.version,
        installed.version_applied,
        installed.version_applied - before,
    )


def _keep_tables(registry: PluginRegistry, manifest: PluginManifest, folder: Path) -> None:
    """CL-915: a genuine built-in without migrations has no schema. A `plugin_schema` row with its
    name is what a removed plugin of somebody else left: that row and its tables stay as they are,
    and say nothing about this package."""
    registry.installed[manifest.id] = Installed(manifest, folder)
    log.info(
        "plugin %s: loaded (sdk 2), version %s, no tables of its own", manifest.id, manifest.version
    )


def _plugin_router(manifest: PluginManifest) -> APIRouter:
    """A plugin's router, prefixed and guarded when it is BUILT (before its `register` runs): the
    guard cannot be added later through `include_router`, which the boot checks forbid."""
    return APIRouter(
        prefix=f"/api/plugins/{manifest.id}",
        dependencies=[_enforced(manifest.id, manifest.title)],
    )


def _refuse_sdk2_routes(
    manifest: ReviewedManifest, ctx: Sdk2Context, guards: dict[str, params.Depends]
) -> None:
    """Every route check of the start, run on ONE SDK 2 plugin's router before anything is
    published or migrated: the router is the loader's own (the context cannot replace it); each
    route carries the plugin's prefix and the loader's guard; the path check; and the boot checks
    (plain inclusions, an auth dependency, only the route kinds the checks judge) on a scratch
    application that holds just this router. The app-level checks stay as the last net."""
    from crewhub_loops.api.security import (
        assert_plain_inclusions,
        assert_route_kinds_known,
        assert_routes_guarded,
        special_guard_problems,
    )
    from crewhub_loops.auth.permission_catalogue import catalogue_problems
    from crewhub_loops.auth.write_boundary import route_problems as write_boundary_problems

    prefix = f"/api/plugins/{manifest.id}"
    router, guard = loader_state.of(ctx).router, guards[manifest.id]
    for route in router.routes:
        path = getattr(route, "path", "")
        if isinstance(route, APIRoute) and not (
            path.startswith(prefix + "/") and guard in route.dependencies
        ):
            raise PluginError(
                f"plugin {manifest.id}: the route {path} is not under {prefix}/ with the"
                " plugin's own guard",
                reason="hooks_invalid",
                plugin=manifest.id,
            )
    _refuse_routes_without_a_project(manifest, router)
    scratch = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    try:
        scratch.include_router(router)
        assert_plain_inclusions(scratch)
        assert_routes_guarded(scratch)
        assert_route_kinds_known(scratch)
        scratch.state.plugin_routes = list(router.routes)  # the objects the loader will register
        late = catalogue_problems(scratch)[0] + write_boundary_problems(scratch)[0]
        if late:
            raise RuntimeError("the permission catalogue or the write boundary: " + "; ".join(late))
        special = special_guard_problems(scratch)
        if special:
            raise RuntimeError(
                "a host, operator, pairing or login guard is the core's: " + ", ".join(special)
            )
    except RuntimeError as exc:
        raise PluginError(
            f"plugin {manifest.id}: its routes are refused ({exc})",
            reason="hooks_invalid",
            plugin=manifest.id,
        ) from None


def _mount_router(app: FastAPI, router: APIRouter) -> None:
    """The route objects THIS loader registers, by identity (CL-847: the permission catalogue's
    boot check exempts exactly these, a core route is never among them), then the router."""
    registered: list[Any] | None = getattr(app.state, "plugin_routes", None)
    if registered is None:
        registered = app.state.plugin_routes = []
    registered.extend(router.routes)
    app.include_router(router)


def _sdk2_context(  # type: ignore[no-untyped-def]
    state: AppState,
    secrets: SecretStore,
    transport,
    manifest: PluginManifest,
    guards: dict[str, params.Depends],
    folder: Path | None = None,
) -> Sdk2Context:
    router = _plugin_router(manifest)
    guards[manifest.id] = router.dependencies[0]  # the loader's own record of its guard
    return Sdk2Context(
        manifest,
        state.db,
        state.bus,
        router,
        secrets.reader_for(manifest.id, manifest.secrets),
        transport,
        state.feature_states,
        lambda project: _switched_on(state, project, manifest.id),
        bundled.timer_tasks(folder, manifest) if folder is not None else frozenset(),
    )


def _mount_sdk2(
    app: FastAPI, registry: PluginRegistry, manifest: PluginManifest, ctx: Sdk2Context
) -> None:
    """After every SDK 2 migration: open the plugin's database (the control is the loader's, in its
    own table), mount the router the loader built, and keep the context the timers read."""
    state = loader_state.of(ctx)
    state.control.open()  # validated and migrated: the loader opens it
    _mount_router(app, state.router)
    installed = registry.installed[manifest.id]
    installed.context = ctx
    if state.reviewed.access is not None:
        installed.permission_policy = plugin_permissions.PluginPolicy.declared(
            state.reviewed, ctx.hooks.checks()
        )
        if plugin_vetoes.may_check(state.reviewed):  # `OPEN_FOR`: nobody now
            installed.watch = plugin_checks.Watch(manifest.id, manifest.title)
            installed.required_watch = plugin_checks.Watch(
                manifest.id, manifest.title, required=True
            )
            installed.guard_owner = ctx
            installed.guard_dispatch = installed.watch.run


def _report_observation(registry: PluginRegistry) -> None:
    report = registry.report_observation
    if report is not None:
        try:
            report()
        except (Exception, asyncio.CancelledError):  # noqa: BLE001
            hook_load.observation_lost("the observation report could not run")


def unload_plugins(registry: PluginRegistry) -> None:
    """Run registered unload hooks in reverse dependency order within the shutdown budget."""
    if registry.unload_registered is not None and registry.progress.may_start():
        try:
            registry.unload_registered()
        except (Exception, asyncio.CancelledError):  # noqa: BLE001
            hook_load.observation_lost("the registry's undos could not run")
    _report_observation(registry)  # direct callers outside the lifespan


def _unload_worker(registry: PluginRegistry) -> "_WorkerCompletion":
    """A synchronous undo cannot be interrupted. Never put it in an executor joined at exit."""
    done = _WorkerCompletion()

    def run() -> None:
        failure: BaseException | None = None
        try:
            unload_plugins(registry)
        except BaseException as exc:
            failure = exc
        done.finish(failure)

    threading.Thread(target=run, daemon=True).start()
    return done


class PluginLifecycle:
    """CL-858 S7: the order of the plugins' whole life behind ONE port of two methods, so the
    lifespan names neither the steps nor their order.

    `open(app, state)`: load every plugin (`setup_plugins`), switch `on_unload` to execute (S8: the
    one hook that is not in observe), then start the timers they registered.
    `close()`: report, stop timers and run undos once. Keep completion handles even after the
    budget expires so the lifespan can decide whether the database can be closed safely.

    The timer starter is injected: the app passes its own module-level `start_plugin_timers`,
    looked up at call time, so the test worlds that replace that name keep working unedited."""

    def __init__(self, start_timers: Callable[[PluginRegistry], None]) -> None:
        self._start_timers = start_timers
        self._registry: PluginRegistry | None = None
        self._closing: PluginRegistry | None = None
        self._worker: _WorkerCompletion | None = None

    def open(self, app: FastAPI, state: AppState) -> PluginRegistry:
        registry = setup_plugins(app, state)  # a refusal here stops the start, as ever
        hook_load.execute_unloads(
            state.services
        )  # S8: `on_unload` runs at the stop (the only hook)
        self._start_timers(registry)
        self._registry = registry  # set only when the whole start went through
        return registry

    def workers_stopped(self) -> bool:
        return (self._worker is None or self._worker.done()) and (
            self._closing is None or all(f.done() for f in self._closing.abandoned_timers)
        )

    async def close(self, *, deadline: float = float("inf")) -> None:
        registry, self._registry = self._registry, None
        if registry is None:
            return
        self._closing = registry
        _report_observation(registry)
        registry.report_observation = None  # the worker must not print it again
        progress = registry.progress
        progress.deadline = min(deadline, time.monotonic() + 2.0)
        try:
            await stop_plugin_timers(registry, deadline=progress.deadline)
            if not progress.total:
                unload_plugins(registry)  # no callbacks, no worker
            elif progress.may_start():
                self._worker = _unload_worker(registry)
                await asyncio.wait(
                    [self._worker.future], timeout=max(0.0, progress.deadline - time.monotonic())
                )
                if self._worker.done():
                    failure = self._worker.failure
                    if failure is not None:
                        raise failure
                else:
                    progress.expired = True
        finally:
            timed_out = progress.total - progress.done if progress.expired else 0
            if timed_out:
                log.warning("plugin unload timed out (TimeoutError)")
            log.info(
                "unload: done %d of %d; timed_out %d; errors %d",
                progress.done,
                progress.total,
                timed_out,
                progress.errors,
            )


_ACTIONS = frozenset(action.id for action in catalogue.ACTIONS)
TIMER_FIRST_DELAY_S = 5  # the first run, so a start-up is not held up by a plugin's cycle
TIMER_STOP_WAIT_S = 1.0  # shared by all callbacks, inside the server's shutdown deadline


@dataclass(eq=False)
class _WorkerCompletion:
    """The worker itself records when it stops using the database. The loop may wake later."""

    future: asyncio.Future[None] = field(
        init=False, default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    failure: BaseException | None = field(init=False, default=None)
    _finished: threading.Event = field(init=False, default_factory=threading.Event)

    def done(self) -> bool:
        return self._finished.is_set()

    def finish(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self._finished.set()
        try:
            self.future.get_loop().call_soon_threadsafe(self._wake)
        except RuntimeError:
            pass  # the loop closed after the shutdown deadline

    def _wake(self) -> None:
        # A late exception must never be left on a future with no waiter to retrieve it.
        if not self.future.done():
            self.future.set_result(None)


@dataclass
class _Timer:
    """One registration's timer: its task, its stop flag, and the worker thread now running."""

    plugin_id: str
    seconds: int
    fn: Callable[[], None]
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    inflight: _WorkerCompletion | None = None
    task: "asyncio.Task[None] | None" = None


def _what_failed(failure: BaseException) -> str:
    """For the log: the kind of error, and which action it was when no role allows it. Never the
    text of the error: that can hold words of a plugin or of a person."""
    kind, detail = type(failure).__name__, getattr(failure, "detail", None)
    if isinstance(failure, ApiError) and isinstance(detail, dict):
        action = detail.get("action")
        if detail.get("reason") == "no_role" and action in _ACTIONS:
            return f"{kind}: no role allows {action}"
    return kind


def _timer_worker(timer: _Timer) -> _WorkerCompletion:
    """A stuck callback must not hold up asyncio.run's default executor shutdown."""
    done = _WorkerCompletion()

    def report(_future: asyncio.Future[None]) -> None:
        if done.failure is not None:
            log.warning(
                "plugin %s: a timer function failed (%s)",
                timer.plugin_id,
                _what_failed(done.failure),
            )

    def run() -> None:
        try:
            if not timer.stop.is_set():  # the worker may first get scheduled during shutdown
                timer.fn()
        except BaseException as exc:
            done.finish(exc)
        else:
            done.finish()

    done.future.add_done_callback(report)
    threading.Thread(target=run, daemon=True).start()
    return done


async def _timer_loop(timer: _Timer) -> None:
    """Wait, run `fn` in a worker thread, wait again. The wait starts when `fn` ends, so a run
    never overlaps itself and a slow `fn` cannot pile runs up. A raising `fn` is logged by plugin
    id and exception name only (`_what_failed`, by the worker) and the timer goes on. The stop
    flag ends the wait at once and is checked before every run; a run that is in flight is kept in
    `timer.inflight` so the stop can AWAIT it (cancelling the task does not join a thread)."""
    delay = float(min(TIMER_FIRST_DELAY_S, timer.seconds))
    while True:
        try:
            await asyncio.wait_for(timer.stop.wait(), timeout=delay)
            return  # stopped while waiting
        except TimeoutError:
            pass
        delay = float(timer.seconds)
        if timer.stop.is_set():  # the wait ended at the same moment as the stop: start nothing
            return
        # No await between the stop check and recording the run on the loop.
        try:
            timer.inflight = _timer_worker(timer)
            await asyncio.shield(timer.inflight.future)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no thread to be had; `report` tells what `fn` raised
            log.warning(
                "plugin %s: a timer function failed (%s)", timer.plugin_id, type(exc).__name__
            )
        finally:
            if timer.inflight is not None and timer.inflight.done():
                timer.inflight = None


def start_plugin_timers(registry: PluginRegistry) -> None:
    """Start the timers the plugins registered with `ctx.every`: ONE asyncio task per
    registration. Called from the lifespan (a running loop) after every plugin loaded."""
    for installed in registry.list():
        if installed.context is None:
            continue
        if loader_state.of(installed.context).timer_tasks:  # read again, now its code was loaded
            folder = bundled.program_plugins_dir() / installed.manifest.id
            if not bundled.timer_tasks(folder, installed.manifest):
                loader_state.no_timer_tasks(installed.context)
        for seconds, fn in installed.context.timers:
            plugin = installed.manifest.id
            timer = _Timer(plugin, seconds, partial(click.run_timer, plugin, fn))
            timer.task = asyncio.get_running_loop().create_task(_timer_loop(timer))
            registry.timers.append(timer)
    for hearer in registry.after_events:  # stopped with the timers, inside the same budget
        stop = asyncio.Event()
        timer = _Timer(hearer.plugin_id, EVERY_S, partial(hearer.run, stop.is_set), stop)
        timer.task = asyncio.get_running_loop().create_task(_timer_loop(timer))
        registry.timers.append(timer)


async def stop_plugin_timers(registry: PluginRegistry, *, deadline: float | None = None) -> bool:
    """Stop scheduling and drain all callbacks together. False keeps their database open."""
    end = time.monotonic() + TIMER_STOP_WAIT_S
    if deadline is not None:
        end = min(end, deadline)
    timers, registry.timers = registry.timers, []
    for timer in timers:
        timer.stop.set()
    running = [t.inflight for t in timers if t.inflight is not None and not t.inflight.done()]
    # Publish liveness before yielding, even if shutdown itself gets cancelled during the drain.
    registry.abandoned_timers.extend(running)
    tasks = [t.task for t in timers if t.task is not None]
    for task in tasks:
        task.cancel()  # shield leaves the callback's completion signal intact
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
    remaining = end - time.monotonic()
    if (tasks or running) and remaining > 0:
        await asyncio.wait([*(worker.future for worker in running), *tasks], timeout=remaining)
    registry.abandoned_timers = [f for f in registry.abandoned_timers if not f.done()]
    if any(not f.done() for f in running):
        log.warning("plugin timer shutdown timed out (TimeoutError)")
    return not registry.abandoned_timers
