"""The tutorial (CL-43 O8a, PLAN-onboarding §5): bodies of `/api/tutorial`."""

from typing import Literal

from crewhub_loops.contracts.common import Response

TutorialStepId = Literal["seen", "planned", "comment", "create", "done"]


class TutorialStepOut(Response):
    id: TutorialStepId
    done: bool


class TutorialRun(Response):
    id: str
    project_slug: str
    project_key: str
    sample_key: str | None
    started_at: str
    removed_at: str | None
    complete: bool
    tickets: int
    steps: list[TutorialStepOut]


class TutorialResponse(Response):
    """`run` is null before the first run; else the open run, or the latest removed one."""

    run: TutorialRun | None
