"""Shared DTO base classes, enums and small shapes. JSON is camelCase; Python is snake_case."""

from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from crewhub_loops.ids import CROCKFORD, ID_LEN, PRINCIPAL_ID_RE

Status = Literal["backlog", "planned", "in_progress", "review", "done"]
# How a Done ticket closed (CL-89): none = done as planned, `rejected` = a person said won't do.
Resolution = Literal["rejected"]
RESOLUTION_REASON_MAX = 280
Priority = Literal["urgent", "high", "normal", "low"]
Kind = Literal["task", "feature", "bug", "question", "grill"]
LabelColor = Literal["coral", "tangerine", "circle", "mist", "ink"]
UserRole = Literal["admin", "member"]
PrincipalRole = Literal["admin", "member", "lead", "router", "probe"]
Theme = Literal["system", "light", "dark"]
PrincipalKind = Literal["user", "agent", "system"]
AgentRole = Literal["lead", "router", "probe"]
DeliveryState = Literal["pending", "claimed", "forwarded", "uncertain", "unroutable", "obsolete"]
DeliveryReason = Literal[
    "new_ticket",
    "assigned",
    "comment",
    "mention",
    "quick_ask",
    "planned",
    "release",
    "stalled",
    "unblocked",
    "dm",
    "lane",
    "report_comment",
    "scheduled",  # CL-497 S4: a scheduled task run (pointer scheduled_run_id)
]
SystemCode = Literal["forwarded", "retrying", "uncertain", "unroutable"]
# CL-649 PR a: the names of `ticket_history.field`, the closed list of the newest CHECK of
# the migrations (050 today), owned here once. `Tx.add_history` takes only these, so a wrong
# name fails when the code is type-checked, not when a row is written; the database's CHECK
# stays the runtime rule. tests/test_migration_chain.py keeps the two lists equal. A NEW name
# needs a migration that rebuilds the table, then a word here.
HistoryField = Literal[
    "status",
    "assignee",
    "waiting_on",
    "title",
    "priority",
    "kind",
    "labels",
    "body",
    "project",
    "comment.edited",
    "comment.deleted",
    "comment.erased",
    "link.added",
    "link.removed",
    "attachment.added",
    "attachment.removed",
    "archived",
    "release",
    "milestone",
    "held",
    "relation",
    "resolution",
    "subtask",
    "parked",
    "park_kept",
    "plugin_status",
]
HISTORY_FIELDS: tuple[str, ...] = get_args(HistoryField)
CommentKind = Literal["normal", "system"]

STATUSES: tuple[Status, ...] = ("backlog", "planned", "in_progress", "review", "done")

PrincipalId = Annotated[str, Field(pattern=PRINCIPAL_ID_RE.pattern)]
TicketId = Annotated[str, Field(pattern=rf"^tk_[{CROCKFORD}]{{{ID_LEN}}}$")]
Title = Annotated[str, Field(min_length=1, max_length=200)]


class Response(BaseModel):
    """Base of every response DTO: camelCase aliases, also accepts snake_case names."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        json_schema_serialization_defaults_required=True,
    )

    def dump(self) -> dict[str, Any]:
        """JSON-ready dict with camelCase keys (what goes on the wire)."""
        return self.model_dump(by_alias=True, mode="json")


class Request(Response):
    """Base of every request DTO: unknown fields are a `validation_error`."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class PrincipalRef(Response):
    id: str
    kind: PrincipalKind
    display_name: str


class HistoryRef(PrincipalRef):
    """Who did it, in a line of a history. The `display_name` of an agent is the one of then, or its
    `id` when that one is not known; `now` is its id of today when it got another one."""

    now: str | None = None


class ProjectRef(Response):
    slug: str
    key: str


class TicketRef(Response):
    id: str
    key: str
    title: str
    from_outside: bool = False  # CL-856: the title is a requester's


class ActorRef(Response):
    id: str
    kind: PrincipalKind


class Page(Response):
    """Cursor pagination: opaque `nextCursor`, `None` on the last page."""

    next_cursor: str | None = None
