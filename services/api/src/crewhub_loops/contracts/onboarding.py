"""The onboarding state (CL-43 O5a, PLAN-onboarding §2.2, §4.2). Request and response bodies of
`/api/onboarding`."""

from typing import Literal

from crewhub_loops.contracts.common import Request, Response

StepName = Literal["tools", "lead", "tailscale", "project", "tutorial", "inbox"]
StepState = Literal["pending", "done", "skipped"]


class StepFacts(Response):
    """What the machine and the data say about a step: `ready` when `done` is allowed, else the
    codes of what is missing. Codes only: nothing of a host (no path, version or name) is here."""

    ready: bool
    missing: list[str]


class StepOut(Response):
    data: dict[
        str, str
    ]  # the ids the step refers to (the lead step: its create action and lane), never text
    step: StepName
    state: StepState
    facts: StepFacts
    updated_at: str
    updated_by: str


class OnboardingResponse(Response):
    steps: list[StepOut]
    completed_at: str | None
    dismissed_at: str | None


class PutStepRequest(Request):
    state: StepState


class DispatchRequest(Request):
    enabled: Literal[True]  # opening is the only act; closing again is not offered
    units_confirmed: bool = (
        False  # the owner's word that the watcher and probe run by hand (no user manager)
    )


class StepResponse(Response):
    step: StepOut
