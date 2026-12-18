"""CL-846: the read-only catalogue of the four switch systems (project features, plugins,
automations, scheduled tasks), per installation and per project. It only reports what each
system's own reader says; nothing is written through it."""

from typing import Literal

from crewhub_loops.contracts.common import Response

CatalogueSystem = Literal["features", "plugins", "automations", "scheduledTasks"]
CatalogueScope = Literal["installation", "project"]


class CatalogueEntryOut(Response):
    system: CatalogueSystem
    key: str
    label: str
    scope: CatalogueScope
    # on/off for a switch, the option or number for an enum or int feature, null = no limit
    value: bool | int | str | None
    default: bool | int | str | None
    revision: int  # the source's revision or version; 0 = never set (the default applies)
    updated_at: str | None = None
    updated_by: str | None = None
    version: str | None = None  # a plugin's manifest version
    write_route: str | None = None  # where the source's own write lives (information only)


class FeatureCatalogueResponse(Response):
    entries: list[CatalogueEntryOut]
