"""The two routes of the designated lead: fetch one brief, leave one answer.

Only advice. Accepting and declining are human routes (`api/intake.py`).
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import private
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_agent
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts import intake_lead as dto
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_desk import LeadDesk
from crewhub_loops.domain.typed_text import check_typed, plain

Lead = Annotated[Principal, Depends(require_agent)]
type DeskOf = Callable[[AppState], LeadDesk | None]


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except store.UnavailableError:
        raise ApiError("unavailable", "Intake is unavailable") from None
    except store.ConflictError:
        raise ApiError("conflict", "This request is no longer waiting for this answer") from None


def _advice(body: dto.IntakeLeadAnswerRequest) -> advice.Advice | None:
    match body.result:
        case "classes":
            return advice.Findings(tuple(advice.Evidence(e.name, e.quote) for e in body.evidence))
        case "ask":
            return advice.Question(body.question)
        case "escalate":
            return advice.Escalation()
        case "failed":
            return None


def lead_routes(desk: LeadDesk | DeskOf) -> APIRouter:
    """`desk`: the one to use, or how to find the one of the running server."""
    router = APIRouter(
        prefix="/api/intake/{project_id}/lead",
        dependencies=[Depends(private), Depends(write_boundary)],
    )

    def current(state: StateDep) -> LeadDesk:
        found = desk if isinstance(desk, LeadDesk) else desk(state)
        if found is None:
            raise ApiError("unavailable", "Intake is unavailable")
        return found

    type Desk = Annotated[LeadDesk, Depends(current)]

    @router.post("/next")
    def next_run(project_id: str, actor: Lead, desk: Desk) -> dto.IntakeLeadNextOut:
        with _refusals():
            work = desk.next(actor, project_id)
        if work is None:
            return dto.IntakeLeadNextOut(run=None)
        brief = work.brief
        return dto.IntakeLeadNextOut(
            run=dto.IntakeLeadRunOut(
                run_id=work.run_id,
                safety=brief.safety,
                prompt=brief.prompt,
                classes=list(brief.classes),
                request=dto.IntakeLeadTextOut(
                    title=brief.data.title,
                    body=brief.data.body,
                    replies=list(brief.data.replies),
                ),
            )
        )

    @router.post("/runs/{run_id}")
    def answer(
        project_id: str,
        run_id: str,
        body: dto.IntakeLeadAnswerRequest,
        actor: Lead,
        desk: Desk,
    ) -> dto.IntakeLeadSavedOut:
        # A question is the only text of the lead that reaches the requester.
        check_typed(plain("question", body.question))(())
        with _refusals():
            desk.answer(actor, project_id, run_id, _advice(body))
        return dto.IntakeLeadSavedOut(saved=True)

    return router
