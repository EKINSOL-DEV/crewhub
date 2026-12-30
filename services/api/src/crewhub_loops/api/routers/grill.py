"""CL-245 Grill: the questions of a `grill` ticket and the answers to them."""

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends

from crewhub_loops.api.bodies import sanitize_input
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.comments import EraseRequest
from crewhub_loops.contracts.grill import (
    AnswerGrillRequest,
    GrillOut,
    GrillResponse,
    PostGrillRequest,
    QuestionIn,
)
from crewhub_loops.domain import comment_erase, typed_text
from crewhub_loops.domain import grill as grill_service
from crewhub_loops.richtext.profiles import BODY_KINDS
from crewhub_loops.richtext.sanitize import refuse_attachments

MOUNT_ORDER = 430  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])


def _out(state: dict) -> GrillResponse:  # type: ignore[type-arg]
    return GrillResponse(grill=GrillOut.model_validate(state))


@router.get("/tickets/{ref}/grill")
def get_grill(state: StateDep, ref: str, principal: PrincipalDep) -> GrillResponse:
    return _out(grill_service.read(state.db, ref, eraser=comment_erase.may(principal)))


def _typed_questions(questions: Sequence[str | QuestionIn]) -> list[typed_text.Typed]:
    """CL-624 step 3: an agent's round, as typed text: each question, its options, the recommended
    answer and any labels it marks as chosen (the fixed words around them are not judged)."""
    out: list[typed_text.Typed] = []
    for q in questions:
        if isinstance(q, str):
            out += typed_text.plain("question", q)
        else:
            out += typed_text.plain("question", q.question, *(q.options or []), q.recommended)
            out += typed_text.plain("question", *(q.chosen or []))
    return out


@router.post("/tickets/{ref}/grill", status_code=201)
def post_grill(
    state: StateDep, ref: str, body: PostGrillRequest, principal: PrincipalDep
) -> GrillResponse:
    return _out(
        grill_service.post_questions(
            state.db,
            state.bus,
            ref,
            actor_id=principal.id,
            questions=list(body.questions),
            addressee=body.addressee,
            check_typed=typed_text.check_typed(_typed_questions(body.questions)),
        )
    )


@router.post("/tickets/{ref}/grill/send")
def send_grill(state: StateDep, ref: str, principal: PrincipalDep) -> GrillResponse:
    return _out(grill_service.send(state.db, state.bus, ref, actor_id=principal.id))


@router.post("/tickets/{ref}/grill/rounds/{round_no}/withdraw")
def withdraw_grill_round(
    state: StateDep, ref: str, round_no: int, principal: PrincipalDep
) -> GrillResponse:
    """CL-813: withdraw ONE round (the one who asked, the project lead, an operator, an admin)."""
    return _out(
        grill_service.withdraw_round(state.db, state.bus, ref, round_no, actor_id=principal.id)
    )


_REFUSE_ATTACHMENTS = refuse_attachments(
    BODY_KINDS["grill_answer"]
)  # a held-back answer has no binding rule for an attachment yet (CL-253 piece 1)


@router.post("/tickets/{ref}/grill/{position}/answer")
def answer_grill(
    state: StateDep, ref: str, position: int, body: AnswerGrillRequest, principal: PrincipalDep
) -> GrillResponse:
    sanitized = (
        None if body.text is not None else sanitize_input(body, hook=_REFUSE_ATTACHMENTS)
    )  # None too when only `chosen` came
    return _out(
        grill_service.answer(
            state.db,
            state.bus,
            ref,
            position,
            actor_id=principal.id,
            text=body.text,
            envelope=None if sanitized is None else sanitized.envelope,
            body_text=None if sanitized is None else sanitized.body_text,
            chosen=body.chosen,
            seen=body.started_from,
            ask_seen="started_from" in body.model_fields_set,
            # the person's own words only; the chosen labels are copied from the question
            check_typed=typed_text.check_typed(
                typed_text.plain("answer", body.text)
                if sanitized is None
                else typed_text.rich("answer", sanitized.doc, sanitized.body_text)
            ),
        )
    )


@router.post("/tickets/{ref}/grill/{position}/erase", status_code=204)
def erase_question(
    state: StateDep,
    ref: str,
    position: int,
    body: EraseRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> None:
    """One question with its answer, for good (CL-967)."""
    comment_erase.erase_question(
        state.db,
        state.bus,
        ref,
        position,
        principal=principal,
        answer_edited_at=body.edited_at,
    )
