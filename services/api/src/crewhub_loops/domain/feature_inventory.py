"""CL-848: the inventory of the built-in features: which feature IDs exist in the release, at which
version and channel, and what each requires (CL-844 analysis 2.2 "reviewed release inventory", 4.4).

A built-in feature is reviewed with the release, so its version, channel and dependencies are
declared here, once. Nothing else invents them. The table is exactly the feature table of 4.4: the
five on/off project features and the two project switches of their own systems. Installation
controls and numeric or option settings are not features (analysis 2.1, core settings) and have no
row.

Two checks, both a refusal at start (a plain error naming the ID):
- `check_inventory` (also run when this module is imported): every on/off project feature of the
  registry has a row, and no row is without a feature;
- `refuse_reserved_ids` (run by the plugin loader): a plugin cannot take an ID the catalogue
  already uses, because two entries of one scope would share it and a dependency on it would be
  ambiguous."""

from collections.abc import Collection, Container, Mapping
from dataclasses import dataclass, field

from crewhub_loops.contracts.feature_catalogue import (
    FeatureCompatibility,
    FeatureDependency,
    FeatureMeta,
)
from crewhub_loops.contracts.plugins import Channel
from crewhub_loops.domain import features
from crewhub_loops.plugins.bundled import BUNDLED_BUILT_INS
from crewhub_loops.semver import satisfies, validate_range

# the feature IDs of the plan (CL-844 analysis 4.4), written once here. A project feature that is
# not listed keeps its key, with `_` as `-`.
FEATURE_IDS = {
    features.RELEASE_REPORT: "release-report",
    features.WATCHDOG_NUDGE: "watchdog-nudge",
}
AUTOMATIONS_ID = "automations"
SCHEDULED_TASKS_ID = "scheduled-tasks"
BRAKE_ID = "scheduled-tasks-brake"
# CL-915: the name of a plugin of our own that is no plugin here yet: `plugins/intake` ships only
# its tables (CL-855, `plugins/intake_guard.py`), which the loader takes apart. Its switch asks for
# checks only core gives (`domain/plugin_permissions.py`), so a plugin of somebody else with this
# name could never be switched on. Not in `reserved_ids()`: that says which saved switches are NOT a
# plugin's.
OUR_PLUGIN_IDS = frozenset({"intake"})


def default_of(entry_id: str) -> bool:
    """What a switch is when no row says: the registry default of a project feature; off for the
    two systems and for a plugin. The one place that says it."""
    for feature in features.REGISTRY.values():
        if feature.type == "bool" and feature_id(feature.key) == entry_id:
            return feature.default is True
    return False


def feature_id(key: str) -> str:
    return FEATURE_IDS.get(key, key.replace("_", "-"))


def writer_for(entry_id: str, installed_plugins: Container[str]) -> tuple[str, str] | None:
    """Which existing write service switches a feature ID (CL-851 6d), derived from the tables
    above, never listed again: (`features`, the project feature's key), (`automations`, ""),
    (`scheduledTasks`, ""), (`plugins`, the plugin ID), or None when the ID is no switch of a
    project. A built-in ID is never a plugin (the loader refuses such a plugin)."""
    for key, feature in features.REGISTRY.items():
        if feature.type == "bool" and feature_id(key) == entry_id:
            return ("features", key)
    if entry_id == AUTOMATIONS_ID:
        return ("automations", "")
    if entry_id == SCHEDULED_TASKS_ID:
        return ("scheduledTasks", "")
    if entry_id in installed_plugins and entry_id not in BUILT_IN:
        return ("plugins", entry_id)
    return None


@dataclass(frozen=True)
class BuiltIn:
    version: str
    channel: Channel
    requires: Mapping[str, str] = field(default_factory=dict)  # feature ID -> version range


# 1.0.0 and stable for all: they are in the release and in use today (CL-844 decisions).
BUILT_IN: dict[str, BuiltIn] = {
    feature_id(features.RELEASES): BuiltIn("1.0.0", "stable"),
    feature_id(features.MILESTONES): BuiltIn("1.0.0", "stable"),
    # a release report is written only when Releases is on too (`domain/reports.py`; analysis 2.5)
    feature_id(features.RELEASE_REPORT): BuiltIn(
        "1.0.0", "stable", {feature_id(features.RELEASES): ">=1.0.0 <2.0.0"}
    ),
    feature_id(features.WATCHDOG_NUDGE): BuiltIn("1.0.0", "stable"),
    feature_id(features.DEPLOY): BuiltIn("1.0.0", "stable"),
    AUTOMATIONS_ID: BuiltIn("1.0.0", "stable"),
    SCHEDULED_TASKS_ID: BuiltIn("1.0.0", "stable"),
}


def check_inventory(built_in: Mapping[str, BuiltIn] = BUILT_IN) -> None:
    """Raise `RuntimeError` when the table and the registries disagree."""
    expected = {feature_id(k) for k, f in features.REGISTRY.items() if f.type == "bool"}
    expected |= {AUTOMATIONS_ID, SCHEDULED_TASKS_ID}
    missing, extra = sorted(expected - set(built_in)), sorted(set(built_in) - expected)
    if missing or extra:
        raise RuntimeError(
            "feature inventory (domain/feature_inventory.py) does not match the features:"
            f" no row for {missing or 'none'}, a row without a feature for {extra or 'none'}"
        )
    for entry_id, row in built_in.items():
        for dep_id, version_range in row.requires.items():
            validate_range(version_range)
            if dep_id not in built_in or dep_id == entry_id:
                raise RuntimeError(
                    f"feature inventory: {entry_id} requires {dep_id}, not a feature"
                )


def check_unique_ids() -> None:
    """Raise `RuntimeError` when two core sources of one scope normalise to the same ID (a set
    would collapse them silently). The error names both keys and their sources."""
    scopes: dict[str, list[tuple[str, list[str]]]] = {
        "project": [
            ("features.REGISTRY", list(features.REGISTRY)),
            ("the automations and scheduled-tasks switches", [AUTOMATIONS_ID, SCHEDULED_TASKS_ID]),
        ],
        "installation": [
            ("features.GLOBAL_REGISTRY", list(features.GLOBAL_REGISTRY)),
            ("the scheduled-tasks brake", [BRAKE_ID]),
        ],
    }
    for scope, sources in scopes.items():
        seen: dict[str, str] = {}
        for source, keys in sources:
            for key in keys:
                entry_id = feature_id(key)
                if entry_id in seen:
                    raise RuntimeError(
                        f"feature inventory: the {scope} ID {entry_id!r} comes from both"
                        f" {seen[entry_id]} and {source} key {key!r}"
                    )
                seen[entry_id] = f"{source} key {key!r}"


check_inventory()
check_unique_ids()


def reserved_ids() -> set[str]:
    """Every ID the catalogue uses for something that is not a plugin."""
    ids = {feature_id(key) for key in features.REGISTRY}
    ids |= {feature_id(key) for key in features.GLOBAL_REGISTRY}
    return ids | set(BUILT_IN) | {BRAKE_ID}


def refuse_reserved_ids(plugin_ids: list[str]) -> str | None:
    """The first plugin ID that the catalogue, or a plugin of our own, already uses, or None."""
    reserved = reserved_ids() | OUR_PLUGIN_IDS
    return next((i for i in plugin_ids if i in reserved), None)


def evaluate(requires: Mapping[str, str], available: Mapping[str, str]) -> list[FeatureDependency]:
    """Each requirement in ID order, with whether `available` (ID -> normalised version) meets it.
    An ID that is not available is never satisfied."""
    return [
        FeatureDependency(
            id=dep_id,
            range=version_range,
            satisfied=dep_id in available and satisfies(available[dep_id], version_range),
        )
        for dep_id, version_range in sorted(requires.items())
    ]


def available_versions(
    plugin_versions: Mapping[str, str], absent: Collection[str] = ()
) -> dict[str, str]:
    """Every feature ID this installation has, with its version: the built-ins, then the plugins
    (`plugin_versions`: ID -> normalised version). An ID that a plugin shares with a built-in is
    ambiguous (the loader refuses it at start): it counts as available for nobody, so no
    dependency on it is reported as met. CL-859 R1a: the two BUNDLED built-ins are the one
    exception, they ARE the built-in (one entry, the built-in's version), never a clash."""
    plugin_versions = {i: v for i, v in plugin_versions.items() if i not in BUNDLED_BUILT_INS}
    out = {entry_id: row.version for entry_id, row in BUILT_IN.items()}
    clash = out.keys() & plugin_versions.keys()
    out = {i: v for i, v in out.items() if i not in clash}
    out.update({i: v for i, v in plugin_versions.items() if i not in clash})
    # CL-859 R1a: a bundled built-in that is unavailable or was removed has no implementation to
    # satisfy a requirement, though its catalogue entry and saved switch stay
    return {i: v for i, v in out.items() if i not in absent}


def built_in_meta(
    entry_id: str, available: Mapping[str, str], sdk: int | None = None
) -> FeatureMeta:
    row = BUILT_IN[entry_id]
    return FeatureMeta(
        version=row.version,
        channel=row.channel,
        compatibility=FeatureCompatibility(sdk=sdk, hooks=None, compatible=True),
        dependencies=evaluate(row.requires, available),
    )
