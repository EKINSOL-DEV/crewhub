"""CL-259 plugins: the manifest of a plugin folder (`plugins/<id>/plugin.json`) and what the API
says about
installed plugins and their per-project switch.

A plugin is TRUSTED code: it runs inside the API with the server's rights and is read like any
pull request
before it is installed. The manifest says what it adds and what it needs; the limits (its own
tables, named
secrets, declared hosts) are rules the loader checks, not a wall."""

import re
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    SecretStr,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_serializer,
    model_validator,
)

from crewhub_loops.contracts.common import Request, Response, Status
from crewhub_loops.semver import MANIFEST_VERSION_PATTERN, VERSION_PATTERN, validate_range

SUPPORTED_SDKS = (2,)
HOOK_API_VERSION = "2.9.0"  # what `requires.hooks` of an SDK 2 manifest is checked against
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


GuardName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,47}$")]


class AccessRule(Request):
    """One exact project action, optionally bound to a single ticket status."""

    model_config = ConfigDict(frozen=True)

    action: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{1,79}$")]
    status: Status | None = None
    guards: tuple[GuardName, ...] = Field(default=(), max_length=16)
    required: tuple[GuardName, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def check_guards(self) -> "AccessRule":
        if len(set(self.guards)) != len(self.guards) or len(set(self.required)) != len(
            self.required
        ):
            raise ValueError("A guard name may appear only once in each list")
        if not set(self.required) <= set(self.guards):
            raise ValueError("Every required check must be a declared guard")
        return self


class PluginAccess(Request):
    model_config = ConfigDict(frozen=True)

    permissions: tuple[AccessRule, ...] = Field(default=(), max_length=64)
    before_disable: GuardName | None = None

    @property
    def guards(self) -> frozenset[str]:
        names = frozenset(g for rule in self.permissions for g in rule.guards)
        return names if self.before_disable is None else names | {self.before_disable}


class PluginManifest(Request):
    """`plugin.json`. Unknown fields are refused: a plugin cannot ask for what the core does not
    know."""

    id: Id
    version: ManifestVersion
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    # any number is read here: the loader leaves out a plugin of an SDK it does not speak (CL-915)
    sdk: int = Field(json_schema_extra={"enum": list(SUPPORTED_SDKS)})
    channel: Channel = "stable"  # CL-848; no field in plugin.json = stable
    access: PluginAccess | None = None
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
    in its own import or `register(ctx)`, `left_out` that the folder is not crewhub's own package;
    `reason` is then the loader's fixed word, and the admin's own words for `removed`)."""

    id: str
    state: Literal["ok", "removed", "unavailable", "left_out"]
    reason: str = ""
    removed_by: str = ""
    removed_at: str = ""
    removable: bool = False
    revision: int = 0  # of its last removal: what a removal or restore sends back
    # recorded, and waiting for the next start of the server
    pending: Literal["removal", "restore"] | None = None
    # its package decides and does not work: what the feature does waits, core does not take over
    waits: bool = False


class PluginRemovalRequest(Request):
    """CL-859: remove a built-in plugin for the whole installation, or restore it."""

    removed: StrictBool
    reason: str = Field(default="", max_length=300)  # required for a removal
    revision: Annotated[StrictInt, Field(ge=0)]

    @model_validator(mode="after")
    def _a_removal_says_why(self) -> Self:
        self.reason = self.reason.strip()
        if self.removed != bool(self.reason):
            raise ValueError("a removal says why, a restore has no reason")
        return self


# CL-915: the loader's word for why it left a plugin out (`plugins/fit.py`)
LeftOutReason = Literal[
    "reserved_id", "prefix_overlap", "hook_version", "sdk_version", "requires_left_out"
]


class LeftOutOut(Response):
    """CL-915: an installed plugin that is not running, because it no longer fits this version. It
    has no switch, page or route; its data stays. `message` says why and what helps; `chain` names
    the left-out plugins it needs, nearest first (`requires_left_out` only); `strange` the files to
    take out of a folder that came with crewhub, when nothing else is wrong with it."""

    id: str
    title: str
    version: str
    reason: LeftOutReason
    message: str
    chain: list[str] = Field(default_factory=list)
    strange: list[str] = Field(default_factory=list)


class HandOverOut(Response):
    """What the last start made of `CHL_LIFECYCLE_DECIDER=plugin`. `since` null: one of the packages
    of Deploy, Releases and Milestones could not be asked (`not_ready`), so the server decides all
    three. With `since` the packages decide, except those in `not_ready`: for `paused` new work
    waits, for the others the server decides."""

    since: str | None
    not_ready: list[Literal["deploy", "releases", "milestones"]]
    paused: list[Literal["deploy", "releases", "milestones"]]


class DecidesOut(Response):
    """Who really decides for one built-in feature now (`plugins/who_decides.py`)."""

    id: Literal[
        "automations",
        "scheduled-tasks",
        "deploy",
        "releases",
        "milestones",
        "watchdog-nudge",
        "release-report",
    ]
    by: Literal[
        "server", "compare", "not_compared", "plugin", "slow", "too_late", "paused", "removed"
    ]


class KeptSecretOut(Response):
    """CL-939: a stored secret that no running plugin reads: its plugin is left out, its folder is
    gone, or it no longer declares the name. Its name only, never anything of the value."""

    plugin_id: str
    name: str
    running: bool  # its plugin runs here, and does not declare this name


class PluginsResponse(Response):
    plugins: list[PluginOut]
    left_out: list[LeftOutOut] = Field(default_factory=list)  # CL-915: installed, not running
    builtins: list[BuiltinOut] = Field(default_factory=list)  # only the bundled built-ins
    # whether the operator's key file for the plugin secrets is usable here (`missing`: not placed)
    secrets_key: SecretsKeyState = "missing"
    # Settings only. No project names or decisions are exposed in this response.
    has_plugin_reviews: bool = False
    # Settings only, and only for an admin. Left out of the answer for anybody else, and while the
    # server decides these three itself as its setting says
    hand_over: HandOverOut | None = None
    # Settings only, and only for an admin; left out of the answer for anybody else
    decides: list[DecidesOut] | None = None
    # Settings only, and only for an admin; left out of the answer for anybody else
    kept_secrets: list[KeptSecretOut] | None = None

    @model_serializer(mode="wrap")
    def _without_what_is_not_told(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]  # noqa: ANN202 - a return type would replace the schema
        out = handler(self)
        if self.hand_over is None:
            out.pop("handOver", None)
            out.pop("hand_over", None)
        if self.decides is None:
            out.pop("decides", None)
        if self.kept_secrets is None:
            out.pop("keptSecrets", None)
            out.pop("kept_secrets", None)
        return out


class PluginSwitchRequest(Request):
    enabled: bool
    revision: int = Field(ge=0)  # what the caller saw (0 = never set): compare-and-swap


PluginDecision = Literal["approve", "opt_in", "withdraw", "revoke"]


class PluginDecisionRequest(Request):
    decision: PluginDecision
    revision: int = Field(strict=True, ge=0)
    comparison: str = Field(pattern=r"^[a-f0-9]{64}$")


class PluginDecisionOut(Response):
    revision: int


class PluginActionOut(Response):
    action: str
    status: Status | None
    guards: list[str]
    required: list[str]


class PluginScopeOut(Response):
    title: str
    version: str
    permissions: list[PluginActionOut]
    before_disable: str | None
    prerequisites: dict[str, str]
    hooks_range: str | None
    hosts: list[str]
    installation_wide: list[str]
    secret_names: list[str]


class PluginReviewOut(Response):
    plugin_id: str
    channel: Channel
    revision: int
    comparison: str
    requested: PluginScopeOut | None
    approved: PluginScopeOut | None
    state: Literal[
        "historical", "restore", "inactive", "unavailable", "pending", "stale", "consent", "ready"
    ]
    actions: list[PluginDecision]
    # Intake, with accepted requests: after an approval it is chosen again what requesters see
    choose_again: bool = False


class PluginReviewsResponse(Response):
    reviews: list[PluginReviewOut]
