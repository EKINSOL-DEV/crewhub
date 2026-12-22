"""CL-259 plugins: the manifest of a plugin folder (`plugins/<id>/plugin.json`) and what the API
says about
installed plugins and their per-project switch.

A plugin is TRUSTED code: it runs inside the API with the server's rights and is read like any
pull request
before it is installed. The manifest says what it adds and what it needs; the limits (its own
tables, named
secrets, declared hosts) are rules the loader checks, not a wall."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr, StringConstraints, field_validator

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.semver import MANIFEST_VERSION_PATTERN, VERSION_PATTERN, validate_range

SUPPORTED_SDKS = (2,)
HOOK_API_VERSION = "2.6.0"  # what `requires.hooks` of an SDK 2 manifest is checked against
PLUGIN_ID = re.compile(r"[a-z0-9-]{2,24}")  # fullmatch: the folder name is the id, byte for byte

Id = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{2,24}$")]
ContributionId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,24}$")]
SecretName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{1,40}$")]
Host = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")]
HostTaskName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{2,63}$")]
# CL-858: a command an SDK 2 plugin may ask the core for (`comment.create`); the closed table of
# names is the hook registry's, which checks every name when the registry is published
CommandName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{1,23}\.[a-z][a-z_]{1,23}$")]
# CL-848: SemVer with an optional prerelease (`1.3.0-beta.2`), and a range of it (`>=1.0.0 <2.0.0`)
SemVer = Annotated[str, StringConstraints(pattern=VERSION_PATTERN)]
# a manifest's own version: SemVer, or what it allowed before (digits only, leading zeros too), so
# no plugin that loaded before stops the start; the catalogue compares the normalised form
ManifestVersion = Annotated[str, StringConstraints(pattern=MANIFEST_VERSION_PATTERN)]
VersionRange = Annotated[str, AfterValidator(validate_range)]
# how mature a feature is (CL-844 analysis 2.3); a manifest that says nothing is `stable`
Channel = Literal["experimental", "alpha", "beta", "stable", "nightly"]


class Contributes(Request):
    """The places a plugin adds to (ids; the web part names each one in its own `web/index.tsx`)."""

    project_tabs: list[ContributionId] = Field(default_factory=list)
    ticket_cards: list[ContributionId] = Field(default_factory=list)


class Requires(Request):
    """What a plugin needs: a range of the hook API (`hooks`, SDK 2 and later) and of other
    features, by feature ID."""

    hooks: VersionRange | None = None
    features: dict[Id, VersionRange] = Field(default_factory=dict, max_length=16)


class PluginManifest(Request):
    """`plugin.json`. Unknown fields are refused: a plugin cannot ask for what the core does not
    know."""

    id: Id
    version: ManifestVersion
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    sdk: int = Field(strict=True, json_schema_extra={"enum": list(SUPPORTED_SDKS)})
    channel: Channel = "stable"  # CL-848; no field in plugin.json = stable
    requires: Requires = Field(default_factory=Requires)  # CL-848; none = needs nothing
    contributes: Contributes = Field(default_factory=Contributes)
    secrets: list[SecretName] = Field(
        default_factory=list
    )  # names only; the values are the Settings screen's (step 3)
    hosts: list[Host] = Field(
        default_factory=list
    )  # the outside hosts it may call (none for hello)
    # CL-259 step 5: the tasks it may ask a MACHINE for, by name; each must be on the core's own
    # closed list (plugins/host_tasks.py), else the start stops
    host_tasks: list[HostTaskName] = Field(default_factory=list, max_length=8)
    # CL-858: the commands an SDK 2 plugin may ask the core for, by name; declared
    # here so the list it was reviewed with is the list it can reach
    commands: list[CommandName] = Field(default_factory=list, max_length=8)
    # CL-273: a route whose path names neither a project (`{slug}`) nor a ticket (`{ref}`) is not
    # held to the project switch, so the loader refuses it unless the manifest declares it here, by
    # its path inside the plugin (`/status`, not `/api/plugins/<id>/status`): an explicit,
    # reviewed "installation-wide"
    installation_wide: list[
        Annotated[str, StringConstraints(pattern=r"^/[A-Za-z0-9/_{}.-]{0,100}$")]
    ] = Field(default_factory=list, max_length=16)

    @field_validator("sdk")
    @classmethod
    def supported_sdk(cls, sdk: int) -> int:
        if sdk not in SUPPORTED_SDKS:
            raise ValueError("this server requires sdk 2. See docs/plugins.md, section 12")
        return sdk


SecretState = Literal["present", "missing", "unreadable"]
SecretsKeyState = Literal["ready", "missing", "unusable"]


class SecretOut(Response):
    """One declared secret: whether it is there, never what it is (no value, length or digest)."""

    name: str
    state: SecretState  # `unreadable`: a row exists but the current key cannot open it
    updated_at: str | None = None
    updated_by: str | None = None


class PluginSecretRequest(Request):
    # a SecretStr: its repr() and str() are fixed (`**********`), so no log, debugger line or
    # dump of this model prints the value; the one call into the store takes it out
    value: SecretStr = Field(min_length=1, max_length=4096)


class PluginOut(Response):
    id: str
    title: str
    version: str
    contributes: Contributes
    enabled: bool | None = None  # only with `?project=<slug>`
    revision: int | None = (
        None  # the switch's revision (0 = never set), only with `?project=<slug>`
    )
    secrets: list[SecretOut] = Field(default_factory=list)  # the names it declares, with state


class BuiltinOut(Response):
    """CL-859: the state of a built-in feature that ships as a plugin (`unavailable` means it failed
    in its own import or `register(ctx)`; `reason` is the loader's fixed word for the step)."""

    id: str
    state: Literal["ok", "removed", "unavailable"]
    reason: str = ""
    removed_by: str = ""
    removed_at: str = ""


# CL-915: the loader's word for why it left a plugin out (`plugins/fit.py`)
LeftOutReason = Literal[
    "reserved_id", "prefix_overlap", "hook_version", "sdk_version", "requires_left_out"
]


class LeftOutOut(Response):
    """CL-915: an installed plugin that is not running, because it no longer fits this version. It
    has no switch, page or route; its data stays. `message` says why and what helps; `chain` names
    the left-out plugins it needs, nearest first (`requires_left_out` only)."""

    id: str
    title: str
    version: str
    reason: LeftOutReason
    message: str
    chain: list[str] = Field(default_factory=list)


class PluginsResponse(Response):
    plugins: list[PluginOut]
    left_out: list[LeftOutOut] = Field(default_factory=list)  # CL-915: installed, not running
    builtins: list[BuiltinOut] = Field(default_factory=list)  # only the bundled built-ins
    # whether the operator's key file for the plugin secrets is usable here (`missing`: not placed)
    secrets_key: SecretsKeyState = "missing"


class PluginSwitchRequest(Request):
    enabled: bool
    revision: int = Field(ge=0)  # what the caller saw (0 = never set): compare-and-swap
