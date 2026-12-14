"""CL-115: the review and process rules of a project and the overrides of one ticket."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue

from crewhub_loops.contracts.common import Request, Response

RuleType = Literal["bool", "enum", "int", "set", "str"]
RuleSource = Literal["default", "project", "ticket"]


class RuleOut(Response):
    key: str
    group: Literal["review", "tests", "gates"]
    label: str
    type: RuleType
    options: list[str] | None = None  # the choices of an `enum` or `set` rule
    minimum: int | None = None  # the range of an `int` rule
    maximum: int | None = None
    default: JsonValue
    value: JsonValue  # the project's value
    revision: int  # 0 = never set: the default applies
    updated_at: str | None = None
    updated_by: str | None = None


class RulesResponse(Response):
    rules: list[RuleOut]


class RuleChangeIn(Request):
    key: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]
    value: JsonValue
    revision: Annotated[int, Field(ge=0)]


class PutRulesRequest(Request):
    """Admin: a batch of changes, all or nothing, each a compare-and-swap on the revision seen."""

    changes: Annotated[list[RuleChangeIn], Field(min_length=1, max_length=32)]


class RuleOverrides(Response):
    """What a person overrode on one ticket (`Ticket.ruleOverrides`)."""

    count: int
    keys: list[str]
    by: str
    at: str
    revision: int


class TicketRuleOut(Response):
    key: str
    group: Literal["review", "tests", "gates"]
    label: str
    value: JsonValue  # the effective value, the one to follow
    source: RuleSource
    project_value: JsonValue
    ticket_value: JsonValue = None


class TicketRulesResponse(Response):
    ticket: str  # the ticket key
    project: str  # the project slug
    effective: dict[str, JsonValue]  # {rule key: value}: the flat map an agent follows
    rules: list[TicketRuleOut]
    overridden: bool
    overrides: dict[str, JsonValue]
    overridden_by: str | None = None
    overridden_at: str | None = None
    revision: int  # of the overrides (0 = none)
    rules_hash: str  # SHA-256 over the sorted effective map


class PutTicketRulesRequest(Request):
    """Admin: replace the ticket's overrides (empty clears). `revision` is the one seen."""

    overrides: dict[Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")], JsonValue]
    revision: Annotated[int, Field(ge=0)]
