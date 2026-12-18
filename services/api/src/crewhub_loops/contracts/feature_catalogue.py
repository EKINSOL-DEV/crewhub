"""CL-846: the read-only catalogue of the four switch systems (project features, plugins,
automations, scheduled tasks), per installation and per project. It only reports what each
system's own reader says; nothing is written through it."""

from typing import Literal, Self

from pydantic import model_validator

from crewhub_loops.contracts.common import Response

CatalogueSystem = Literal["features", "plugins", "automations", "scheduledTasks"]
CatalogueScope = Literal["installation", "project"]
# a switch has a default and a revision of its own; a setting is a number or an option kept in its
# own store; a fact (an installed plugin, the effective brake) is read, not switched: it has
# neither a default nor a revision
CatalogueKind = Literal["switch", "setting", "fact"]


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
    version: str | None = None  # a plugin's manifest version
    write_route: str | None = None  # where the source's own write lives (information only)

    @model_validator(mode="after")
    def _kind_decides_the_shape(self) -> Self:
        if self.kind == "fact" and (self.default is not None or self.revision is not None):
            raise ValueError("a fact has no default and no revision")
        if self.kind != "fact" and self.revision is None:
            raise ValueError("a switch or a setting carries its source's revision")
        return self


class FeatureCatalogueResponse(Response):
    entries: list[CatalogueEntryOut]
