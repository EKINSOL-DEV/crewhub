"""CL-846: the catalogue of the four switch systems (project features, plugins, automations,
scheduled tasks), per installation and per project. It only reports what each system's own reader
says. CL-851 (6d) adds the one write request of a switch, `PutFeatureStateRequest`; the catalogue
itself writes nothing."""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, StrictInt, model_validator

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.plugins import Channel, LeftOutReason, SemVer

CatalogueSystem = Literal["features", "plugins", "automations", "scheduledTasks"]
CatalogueScope = Literal["installation", "project"]
# a switch has a default and a revision of its own; a setting is a number or an option kept in its
# own store; a fact (an installed plugin, the effective brake) is read, not switched: it has
# neither a default nor a revision
CatalogueKind = Literal["switch", "setting", "fact"]
# why a switch that is ON does not work now (CL-849; CL-844 analysis 2.5). The saved decision stays;
# only an existing condition that really stops the feature is a reason. One reason per entry, in
# this order of precedence: the project is archived, the installation stops it (the brake, the
# dispatch gate, the watchdog mode), it is incompatible, its own package is unavailable,
# a dependency is unavailable, a dependency is not effectively on.
CatalogueReason = Literal[
    "project_archived",
    "installation_paused",  # the scheduled-tasks brake (the operator's or the owner's)
    "dispatch_closed",  # the installation's dispatch gate is closed: no scheduled run, no nudge
    "watchdog_off",  # the watchdog is off: its scheduling threads do not start, so no task runs
    "watchdog_not_nudging",  # the watchdog mode is `observe` or `off`: nothing is sent
    "plugin_gone",  # a plugin that is not installed (any more) or did not start: it can go off
    "plugin_gone_required",  # the same, and its required check refuses changes until it goes off
    "plugin_removed",  # an admin removed its built-in plugin (CL-859): nothing is sent or written
    "incompatible",
    "package_unavailable",  # its own package is missing or did not start: no new work
    "package_slow",  # it works; only its lists take too long, so they are not asked any more
    "dependency_unavailable",  # a dependency is missing or at a version that is not accepted
    "dependency_off",  # a dependency is off, or is itself on but not working
]


class FeatureCompatibility(Response):
    """What a feature asks of this server, and whether it is met (CL-848)."""

    sdk: int | None  # the plugin SDK version it is written for; null for a built-in feature
    hooks: str | None  # the range of the hook API it asks for (SDK 2 and later); null = none
    compatible: (
        bool  # its SDK and hook-API requirements are met (no hook API yet: a range is unmet)
    )


class FeatureDependency(Response):
    id: str  # the feature ID it needs
    range: str  # the versions it accepts, as the manifest says
    satisfied: bool  # a feature of that ID is installed here at such a version, on or off


class FeatureMeta(Response):
    """What a feature says about itself. Only a switch or an installed plugin has it (a setting or
    the brake is not a feature in the plan's sense)."""

    version: SemVer
    channel: Channel
    compatibility: FeatureCompatibility
    dependencies: list[FeatureDependency]


class FeatureRemovedOut(Response):
    """CL-859: an admin removed the plugin of this built-in feature, and why, in their words."""

    reason: str
    removed_by: str
    removed_at: str


class CatalogueEntryOut(Response):
    # the feature ID of the CL-844 plan, unique within a scope; `system` and `key` say where the
    # value is read from
    id: str
    system: CatalogueSystem
    key: str
    label: str
    scope: CatalogueScope
    kind: CatalogueKind
    # on/off for a switch, the option or number for an enum or int feature, null = no limit
    value: bool | int | str | None
    # default and revision belong to a switch; both are null for a fact (a default can also be
    # null = no limit). revision: the source's own; 0 = never set, so the default applies.
    default: bool | int | str | None
    revision: int | None
    updated_at: str | None = None
    updated_by: str | None = None
    meta: FeatureMeta | None = None  # version, channel, compatibility, dependencies (CL-848)
    write_route: str | None = None  # where the source's own write lives (information only)
    # CL-849, project scope: whether the CALLER may use `write_route` (the route's own rule, read
    # here for the screen; the route still decides) and why an ON switch is not effective. Both
    # null when not told (installation scope, a setting, a fact).
    can_change: bool | None = None
    reason: CatalogueReason | None = None
    blocked_by: list[str] = []  # the feature IDs behind a dependency reason; empty otherwise
    # a built-in's switch, on or off: the folder with its name is not crewhub's own package, so it
    # was left out and nothing of it runs. `reason` says whether the feature itself still works.
    left_out: LeftOutReason | None = None
    removed: FeatureRemovedOut | None = None  # the same, for one an admin removed
    asks_to_listen: bool = False  # CL-936, a plugin: its switch says first what it hears
    listens: bool = False  # and it hears this project now

    @model_validator(mode="after")
    def _kind_decides_the_shape(self) -> Self:
        if self.kind == "fact" and (self.default is not None or self.revision is not None):
            raise ValueError("a fact has no default and no revision")
        if self.kind != "fact" and self.revision is None:
            raise ValueError("a switch or a setting carries its source's revision")
        return self


class FeatureCatalogueResponse(Response):
    entries: list[CatalogueEntryOut]


class PutFeatureStateRequest(Request):
    """CL-851 (6d): switch one feature of a project through the one write route. `revision` is the
    one the caller saw (0 for a feature never set), as in each of the four writes it calls."""

    enabled: StrictBool  # a real boolean: 1 and "on" are refused, as the old routes refuse them
    revision: Annotated[StrictInt, Field(ge=0)]  # a real integer, not a boolean or a string
    # a plugin: the person read on the page what it hears, and says yes
    listens: StrictBool = False
