"""CL-312 S1: the Automations routes (contract: tasks/CL-312-S1-api-contract.md). camelCase JSON.

The REQUEST bodies are not pydantic models on purpose: the ONE validator (`domain/automations.py`)
reads the raw object and reports every problem with its path, a stable code and a sentence, so a
person sees the same words from POST, PUT and validate. The responses are typed here.
"""

from typing import Annotated, Any, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class AgentRemovedOut(Response):
    """CL-952: a rule that is not on names an agent that was removed after it was chosen."""

    name: str
    again: bool  # there is an agent of that name again: another one


class AutomationOut(Response):
    id: str
    project_slug: str
    name: str
    position: int
    state: str  # draft | on | off in S1 (proposed, declined belong to S5)
    when: dict[str, Any]
    moment: str  # derived from `when`, never stored
    filters: dict[str, Any]
    actions: list[dict[str, Any]]
    stop_after: bool
    version: int
    created_by: str
    created_at: str
    updated_by: str
    updated_at: str
    deleted_at: str | None = None  # non-null only on the answer to a DELETE
    # CL-312 S5: set on a lead's proposal (and kept on the draft a person opens from it)
    proposed_by: str | None = None
    reason: str | None = None
    change_of: str | None = None
    agent_removed: AgentRemovedOut | None = None  # CL-952 (the lists only)
    # The filters that cannot be read: it never runs until they are chosen again (lists only)
    unreadable_filters: list[str] = []
    unreadable_actions: list[int] = []  # the same for its actions: where they stand


class AutomationSettingsOut(Response):
    enabled: bool
    version: int  # 0 = never set (no row): off
    updated_by: str | None
    updated_at: str | None


class AutomationLayoutPoint(Response):
    x: int
    y: int


class AutomationLayoutOut(Response):
    """CL-496 S1: where each node of the graph sits; `version` 0 = never saved (no nodes)."""

    nodes: dict[str, AutomationLayoutPoint]
    version: int
    updated_by: str | None
    updated_at: str | None


class AutomationLayoutResponse(Response):
    layout: AutomationLayoutOut


class AutomationResponse(Response):
    automation: AutomationOut


class AutomationsResponse(Response):
    automations: list[AutomationOut]
    proposals: list[AutomationOut]  # the OPEN proposals of leads (state `proposed`), oldest first
    settings: AutomationSettingsOut


class AutomationSettingsResponse(Response):
    settings: AutomationSettingsOut


class MissedAutomationOut(Response):
    sequence: int
    ticket: str | None  # its key, None when the ticket is gone
    moment: str
    reason: Literal["changed", "expired", "unreadable"]


class AutomationRecoveryOut(Response):
    """The events that wait for the automations plugin, and the ones that were missed."""

    paused: bool
    waiting: int
    first_expires: str | None  # when the first waiting event is too old to run
    missed: list[MissedAutomationOut]
    revision: int


class AutomationRecoveryResponse(Response):
    recovery: AutomationRecoveryOut


class DismissMissedAutomationRequest(Request):
    revision: Annotated[int, Field(ge=0)]  # the revision that was read


class AutomationSchemaResponse(Response):
    schema_: dict[str, Any] = Field(alias="schema")  # `schema` is a BaseModel attribute


class ValidationErrorOut(Response):
    path: str
    code: str
    message: str


class ValidateResponse(Response):
    ok: bool
    automation: dict[str, Any] | None  # the NORMALISED body when ok
    errors: list[ValidationErrorOut]


class PreviewResponse(Response):
    """CL-312 S2 (contract section 13.2): what an automation WOULD have done on the project's recent
    history. Nested shapes are plain objects (documented in the contract); read-only."""

    ok: bool
    errors: list[ValidationErrorOut]
    automation: dict[str, Any] | None
    project_enabled: bool
    window: dict[str, Any]
    entries: list[dict[str, Any]]
    counts: dict[str, int]


class DraftOut(Response):
    name: str
    when: dict[str, Any]
    filters: dict[str, Any]
    actions: list[dict[str, Any]]
    why: str
    installed: bool
    # CL-489: only on the project's list: why the install would refuse this draft now
    # (None = it would be added)
    refused: str | None = None


class RuleThatAppliesOut(Response):
    n: int
    rule: str
    source: str  # automation | server | postman | lead skill
    state: str  # draft | applies | later
    needs: str | None = None


class DraftsResponse(Response):
    type: str | None
    drafts: list[DraftOut]
    applies: list[RuleThatAppliesOut]


class InstallSkippedOut(Response):
    name: str
    reason: str


class InstallDraftsResponse(Response):
    created: list[str]
    skipped: list[InstallSkippedOut]
    labels_created: list[str] = []  # CL-492: the labels made for the drafts that were added
