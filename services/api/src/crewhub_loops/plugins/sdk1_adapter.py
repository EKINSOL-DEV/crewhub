"""CL-848: the SDK 1 adapter. An existing plugin (`sdk: 1`) says its version, and may say a channel
and what it requires; this wraps that into the metadata every feature of the catalogue carries.
It only reads the manifest: nothing about loading, enablement or installation goes through it.

A plugin whose manifest names no channel is `stable`, and one that requires nothing has no
dependencies, so every plugin installed before CL-848 is `stable`, compatible, dependency-free."""

from collections.abc import Mapping

from crewhub_loops.contracts.feature_catalogue import (
    FeatureCompatibility,
    FeatureDependency,
    FeatureMeta,
)
from crewhub_loops.contracts.plugins import SDK_VERSION, PluginManifest
from crewhub_loops.semver import normalise, satisfies


def adapt(manifest: PluginManifest, available: Mapping[str, str]) -> FeatureMeta:
    """`available` maps each feature ID this installation has to its normalised version."""
    hooks = manifest.requires.hooks
    return FeatureMeta(
        version=normalise(manifest.version),  # the plugin list keeps the manifest's own string
        channel=manifest.channel,
        compatibility=FeatureCompatibility(
            sdk=manifest.sdk,
            hooks=hooks,
            # the loader refuses another `sdk`; this server has no hook API yet, so a plugin that
            # asks for a range of it cannot be met
            compatible=manifest.sdk == SDK_VERSION and hooks is None,
        ),
        dependencies=[
            FeatureDependency(
                id=feature_id,
                range=version_range,
                satisfied=feature_id in available
                and satisfies(available[feature_id], version_range),
            )
            for feature_id, version_range in sorted(manifest.requires.features.items())
        ],
    )
