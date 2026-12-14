"""The named ticket templates (CL-293, CL-369): `GET /api/ticket-templates` and the
owner's/admin's writes.

A template is DATA since CL-369 part 2 (`domain/ticket_template_store.py`): `name` is its stable
id, `label` the name shown, `body` the ticket editor's own envelope (a level-2 heading and an
empty bullet per section), `hints` a heading's one line of help (placeholder text, never stored in
a ticket). `sections` is DERIVED from the body's level-2 headings, so the readers that predate the
store (the CLI's `crewhub ticket template`, the part 1 menu) keep working.
"""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.richtext import RichBody

TicketKind = Literal["task", "feature", "bug", "question", "grill"]
TemplateName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]


class TemplateSectionOut(Response):
    id: str
    title: str
    hint: str | None = None  # a line of help; shown as placeholder text, never stored in a ticket


class TicketTemplateOut(Response):
    name: str
    label: str  # the name shown; the name is the id the CLI and the project types use
    sections: list[TemplateSectionOut]
    kinds: list[TicketKind]  # the ticket kinds it fits (the Templates menu lists those first)
    archived: bool = False
    version: int = 1
    used_by: list[str] = []  # the project type ids that have it assigned


class TemplateRevisionOut(Response):
    version: int  # the version that state had
    actor_id: str  # who replaced it
    ts: str


class TicketTemplateFull(TicketTemplateOut):
    body: RichBody
    hints: dict[str, str]  # heading text -> hint
    revisions: list[TemplateRevisionOut]


class TicketTemplatesResponse(Response):
    templates: list[TicketTemplateOut]


class TicketTemplateResponse(Response):
    template: TicketTemplateFull


class CreateTemplateRequest(Request):
    name: TemplateName
    label: Annotated[str, Field(min_length=1, max_length=40)]
    kinds: list[TicketKind] = []
    body: RichBody
    hints: dict[str, str] = {}


class UpdateTemplateRequest(Request):
    version: int  # the version the editor loaded: a stale one is 409 `version_conflict`
    label: Annotated[str, Field(min_length=1, max_length=40)]
    kinds: list[TicketKind] = []
    body: RichBody
    hints: dict[str, str] = {}


class StartersResponse(Response):
    added: list[str]
    kept: list[str]


class ResolvedTemplateResponse(Response):
    template: TicketTemplateFull | None
    via: Literal["kind", "default"] | None  # (type, kind), else (type, *), else none
