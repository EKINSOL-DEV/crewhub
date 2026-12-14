"""CL-377 S3/S4: the FILE a project type (with its templates) is exported to and imported from.

One format, both directions: a closed model (`extra="forbid"`, camelCase), so a key that is not
listed here is never written and never accepted. It holds ONLY what the editor holds: a type's id,
label, explainer, skill NAMES and template assignments, and each template's name, label, kinds,
body (the ticket editor's own envelope) and hints. Never a person, project, ticket, agent, key,
secret, host or URL, and no timestamp but `exportedAt`.
"""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.richtext import RichBody
from crewhub_loops.contracts.ticket_templates import TicketKind

FORMAT: Literal["crewhub-project-types"] = "crewhub-project-types"
VERSION: Literal[1] = 1


class FileType(Request):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
    label: Annotated[str, Field(min_length=1, max_length=40)]
    explainer: Annotated[str, Field(min_length=1, max_length=400)]
    skills: list[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]] = []
    # "*" is the type's default template, a ticket kind is for that kind only; the values name
    # templates that are in the same file (or already on the machine that imports it)
    templates: dict[str, str] = {}


class FileTemplate(Request):
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
    label: Annotated[str, Field(min_length=1, max_length=40)]
    kinds: list[TicketKind] = []
    body: RichBody
    hints: dict[str, str] = {}


class ProjectTypesFile(Request):
    format: Literal["crewhub-project-types"]
    version: Literal[1]
    exported_at: str
    types: list[FileType] = []
    templates: list[FileTemplate] = []


# -- the import (CL-377 S4): the plan the person sees, their choices, the summary ----------

ImportKind = Literal["template", "type"]
ImportStatus = Literal["new", "same", "clash", "invalid"]
ImportChoice = Literal["keep", "replace", "copy"]


class ImportItemOut(Response):
    """One thing in the file: `key` is the template's name or the type's id (pattern-checked, so
    safe to show as they are); `label` is the file's text, to be shown as plain text."""

    kind: ImportKind
    key: str
    label: str
    status: ImportStatus
    choices: list[ImportChoice] = []  # what the person may choose for a `clash`; empty otherwise
    reason: Literal["builtin", "archived"] | None = None  # why a clash has the choices it has
    problem: str | None = None  # an `invalid` item: OUR sentence, never the file's words
    left_out: list[str] = []  # `skill:<name>`, `assignment:<kind>`: shown, never imported


class ImportPlanOut(Response):
    items: list[ImportItemOut]
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ImportApplyIn(Request):
    """The file as previewed, a choice for every clash, and the preview's digest."""

    file: dict[str, object]
    file_name: Annotated[str, Field(max_length=200)] | None = None
    choices: dict[str, ImportChoice] = {}
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ImportResultOut(Response):
    added: list[str] = []
    replaced: list[str] = []
    copied: list[str] = []
    kept: list[str] = []
    left_out: list[str] = []
