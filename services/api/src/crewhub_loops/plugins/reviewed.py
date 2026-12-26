"""CL-858 (S3): the reviewed manifest of an SDK 2 plugin, frozen ONCE before any plugin code runs.
Everything the loader and the context decide with (the plugin id, the commands, the host tasks,
the hosts, the installation-wide routes, the secrets) is read from this object, never from a
manifest object a plugin can reach."""

from dataclasses import dataclass

from crewhub_loops.contracts.plugins import (
    Channel,
    PluginAccess,
    PluginManifest,
    SettingsSection,
)


@dataclass(frozen=True)
class ReviewedManifest:
    id: str
    title: str
    sdk: int
    commands: tuple[str, ...]
    host_tasks: tuple[str, ...]
    hosts: tuple[str, ...]
    installation_wide: tuple[str, ...]
    secrets: tuple[str, ...]
    channel: Channel
    prerequisites: tuple[tuple[str, str], ...]
    hooks_range: str | None
    access: PluginAccess | None
    version: str
    settings: tuple[SettingsSection, ...] = ()
    listens: bool = False
    for_agents: str | None = None

    @classmethod
    def of(cls, manifest: PluginManifest) -> "ReviewedManifest":
        return cls(
            manifest.id,
            manifest.title,
            manifest.sdk,
            tuple(manifest.commands),
            tuple(manifest.host_tasks),
            tuple(manifest.hosts),
            tuple(manifest.installation_wide),
            tuple(manifest.secrets),
            manifest.channel,
            tuple(sorted(manifest.requires.features.items())),
            manifest.requires.hooks,
            manifest.access.model_copy(deep=True) if manifest.access is not None else None,
            manifest.version,
            tuple(s.model_copy(deep=True) for s in manifest.settings),
            manifest.listens,
            manifest.for_agents,
        )
