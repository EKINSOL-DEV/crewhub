"""CL-915: which installed plugin no longer FITS this version of the server, and is left out.

An update must not stop a server over a plugin of somebody else that was fine before. Such a plugin
is left out, and the server starts, for five reasons only: its id is one the server now
uses itself, its table prefix overlaps tables kept here, its hook API range excludes this server,
its SDK is not one this server speaks, or it wants to check a write that no plugin may check
(`plugin_vetoes`). A plugin that needs a left-out plugin is left out with it, with the chain in the
reason. A changed or damaged package of `NOT_OURS_IS_LEFT_OUT` is left out too. Everything else
stops the start as before: a genuine plugin of this program (`SHIPPED_PLUGINS`) that does not fit, a
changed one outside `NOT_OURS_IS_LEFT_OUT`, an invalid `plugin.json`, two installed plugins that
overlap, a failing import, `register` or migration.

Decided before any plugin migrates or is imported: a left-out plugin runs no code and no migration,
and has no route, timer or hook. Its tables, secrets and project switches stay as they are. Pure:
nothing here reads a file or the database."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from crewhub_loops.contracts.plugins import LeftOutReason, PluginManifest
from crewhub_loops.domain.feature_inventory import OUR_PLUGIN_IDS, refuse_reserved_ids
from crewhub_loops.plugins import migrations
from crewhub_loops.plugins.errors import PluginError

# The plugins this program ships (the folders of `plugins/`; a test holds the two equal). One of
# these that does not fit is our own mistake, so it stops the start. Decided by the id alone, with
# one exception: `NOT_OURS_IS_LEFT_OUT`.
SHIPPED_PLUGINS = frozenset(
    {
        "automations",
        "bitbucket",
        "deploy",
        "git",
        "hello",
        "milestones",
        "release-report",
        "releases",
        "scheduled-tasks",
        "threads",
        "watchdog-nudge",
    }
)

# Every plugin of our own. While the project roles are on, no other one may be on: the click on On
# (`roles_switch`) and the switch of a plugin (`domain/plugins.py`) both ask this list.
OURS = SHIPPED_PLUGINS | OUR_PLUGIN_IDS

# Which of OURS may be an EMPTY folder: crewhub then starts as if the folder were not there. Only
# one that takes no rule away with it, and each says why. Every other one of ours stops the start, a
# new one too until it is added here. Intake is not: it has a required check, and what a person
# erased there is finished only while its folder is there.
STARTS_WITHOUT: Mapping[str, str] = MappingProxyType(
    {
        "automations": "core keeps the rules; when the package decides, its events wait",
        "bitbucket": "it checks nothing outside its own pages, and those go with it",
        "deploy": "core keeps every refusal; when the package decides, no new deploy starts",
        "git": "it checks nothing outside its own pages and timer, and those go with it",
        "hello": "it checks nothing",
        "milestones": "core keeps every refusal; when the package decides, new work waits",
        "release-report": "it writes words only; when the package decides, they wait",
        "releases": "core keeps every refusal; when the package decides, no new release starts",
        "scheduled-tasks": "core checks every task; when the package decides, no new run starts",
        "threads": "the rules are core's, and without the package every road of Threads is shut",
        "watchdog-nudge": "core keeps the rules; when the package decides, no nudge goes out",
    }
)

_NONE: Mapping[str, tuple[str, ...]] = MappingProxyType({})

ISSUES = "https://github.com/EKINSOL-DEV/crewhub/issues"

# No name is suggested: a plugin that was here before may have left switches, secrets or tables
# under it, and the renamed plugin would take them over.
_NEW_NAME = (
    " (take a name that no plugin had here before: it starts with empty tables and is off in every"
    " project; what this plugin kept stays under the old name)"
)


def _rename(plugin_id: str) -> str:
    """What a rename is. Less than this stops the next start: a migration may only name the tables
    of its own plugin."""
    return (
        f"rename the plugin (its folder, its id, and every {migrations.prefix_of(plugin_id)} name"
        " in its migrations and code)"
    )


@dataclass(frozen=True)
class Misfit:
    """Why one plugin does not fit: the reason word, and the refusal that is raised instead when
    the plugin is one of ours."""

    reason: LeftOutReason
    error: PluginError


@dataclass(frozen=True)
class LeftOut:
    """One plugin that is installed and not running. `chain`: the left-out plugins it needs, nearest
    first (only for `requires_left_out`); `message`: one plain sentence for the admin."""

    id: str
    title: str
    version: str
    reason: LeftOutReason
    message: str
    chain: tuple[str, ...] = ()
    strange: tuple[str, ...] = ()  # what to take out of a folder of ours; the rest of it is right


# Our genuine package (`plugins/bundled.py`) that does not FIT this server stops the start: that is
# our own mistake. A folder with one of these names that is not that package is left out and the
# server starts, in any plugins folder: somebody else's plugin, and ours when it was changed or
# damaged. Where such a package decides, new work waits and the Features table says so.
NOT_OURS_IS_LEFT_OUT = frozenset(
    {
        "automations",
        "deploy",
        "milestones",
        "release-report",
        "releases",
        "scheduled-tasks",
        "watchdog-nudge",
    }
)


def what_is_strange(plugin_id: str, names: tuple[str, ...]) -> str:
    shown = ", ".join(repr(f"plugins/{plugin_id}/{name}") for name in names[:5])
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return f"came with crewhub and holds what does not belong there: {shown}{more}"


def _take_out(plugin_id: str, names: tuple[str, ...]) -> str:
    return (
        f"plugin {plugin_id}: its folder {what_is_strange(plugin_id, names)}."
        " Take that out of the folder and start crewhub again"
    )


def refuse_reserved(ids: Iterable[str], strange: Mapping[str, tuple[str, ...]] = _NONE) -> None:
    """CL-848: an ID the feature catalogue already uses (a built-in feature, a setting) is not a
    plugin's: two entries of one scope would share it. Nor is the name of a plugin of our own."""
    taken = refuse_reserved_ids(list(ids))
    if taken is not None:
        if names := strange.get(taken, ()):
            raise PluginError(_take_out(taken, names), reason="reserved_id", plugin=taken)
        # ours, changed or damaged: a new name is no way out for that one
        ours = "if this folder came with crewhub, put back the folder of this version; if not, "
        raise PluginError(
            f"plugin {taken}: its id is one crewhub uses itself, for a feature, a setting"
            f" or a plugin of its own: {ours if taken in NOT_OURS_IS_LEFT_OUT else ''}"
            f"{_rename(taken)}, not to a name that begins with"
            f" {taken}- when it has tables here{_NEW_NAME}",
            reason="reserved_id",
            plugin=taken,
        )


def refuse_recorded_overlap(
    ids: Iterable[str], recorded: Collection[str], without_migrations: Collection[str] = ()
) -> None:
    """CL-879: a removed plugin keeps its tables and its `plugin_schema` row. A plugin whose table
    prefix overlaps the prefix of a RECORDED id other than its own would own those kept tables
    (`demo` and a kept `p_demo_other_notes`): refused before anything is migrated, naming both. A
    plugin re-added under its own id keeps its tables.

    `without_migrations`: the genuine bundled built-ins whose package brings none. One is spared,
    also when a removed plugin left a row under its own name: it opens no write and runs no
    migration, so it touches no kept table."""
    for a in ids:
        if a in without_migrations:
            continue
        for r in recorded:
            if migrations.prefixes_overlap(a, r):
                pa, pr = migrations.prefix_of(a), migrations.prefix_of(r)
                advice = f": {_rename(a)}{_NEW_NAME}"
                whose = "a plugin that was installed here before and keeps its tables"
                if r in OUR_PLUGIN_IDS:
                    whose = "a plugin of crewhub itself"
                if a in SHIPPED_PLUGINS:  # nobody can rename one of ours
                    advice = (
                        f". crewhub ships {a} itself, so a new name is no way out:"
                        f" the kept tables {pr}... are in the way."
                        f" Report it to us with this output: {ISSUES}"
                    )
                raise PluginError(
                    f"plugin {a}: its table names ({pa}...) overlap those of {r} ({pr}...),"
                    f" {whose}{advice}",
                    reason="prefix_overlap",
                    plugin=a,
                )


def left_out(
    manifests: Collection[PluginManifest],
    misfits: Mapping[str, Misfit],
    *,
    genuine: Collection[str] = (),
    recorded: Collection[str] = (),
    without_migrations: Collection[str] = (),
    foreign: Collection[str] = (),
    strange: Mapping[str, tuple[str, ...]] = _NONE,
) -> tuple[LeftOut, ...]:
    """The plugins to leave out, in ID order; a `PluginError` when one of OURS does not fit.
    `misfits`: what reading the manifests found (the hook API and SDK versions); `genuine`: the
    bundled built-ins the start approved (their id is the feature's); `recorded`: the ids with a
    `plugin_schema` row; `foreign`: those of `NOT_OURS_IS_LEFT_OUT` that are not genuine;
    `strange`: per id, what does not belong in a folder of ours (`bundled.strange_files`)."""
    names: dict[str, Misfit] = {}
    for m in manifests:
        try:
            if m.id not in genuine:
                refuse_reserved([m.id], strange)
            refuse_recorded_overlap([m.id], recorded, without_migrations)
        except PluginError as exc:
            reserved = exc.reason == "reserved_id"
            names[m.id] = Misfit("reserved_id" if reserved else "prefix_overlap", exc)
    found = {**misfits, **names}  # a name to change is said first: no newer version solves that
    for plugin_id in sorted(found):
        if plugin_id in SHIPPED_PLUGINS and plugin_id not in foreign:
            raise found[plugin_id].error
    out = {
        m.id: LeftOut(
            m.id,
            m.title,
            m.version,
            found[m.id].reason,
            str(found[m.id].error),
            strange=strange.get(m.id, ()) if found[m.id].reason == "reserved_id" else (),
        )
        for m in manifests
        if m.id in found
    }
    _add_dependants(out, manifests)
    return tuple(out[i] for i in sorted(out))


def _add_dependants(out: dict[str, LeftOut], manifests: Collection[PluginManifest]) -> None:
    """Add every plugin of somebody else that needs one of `out`, nearest first, until no more is
    found. Only a LEFT-OUT requirement counts: one that is not installed is reported as ever. One of
    ours keeps running, without the plugin it asked for."""
    waiting = {m.id: m for m in manifests if m.id not in out and m.id not in SHIPPED_PLUGINS}
    while True:
        level: dict[str, LeftOut] = {}
        for plugin_id, m in sorted(waiting.items()):
            needed = next((r for r in sorted(m.requires.features) if r in out), None)
            if needed is None:
                continue
            cause = out[needed]
            chain = (needed, *cause.chain)
            root = out[chain[-1]]
            level[plugin_id] = LeftOut(
                plugin_id,
                m.title,
                m.version,
                "requires_left_out",
                f"plugin {plugin_id}: it needs {', which needs '.join(chain)},"
                f" and that is left out. {root.message}",
                chain,
            )
        if not level:
            return
        out.update(level)
        for plugin_id in level:
            del waiting[plugin_id]
