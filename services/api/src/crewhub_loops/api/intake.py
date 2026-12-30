"""The Intake routes for people. `api/routers/intake.py` mounts them.

The host is core's own authority, never a plugin object. Without one every route here answers
`unavailable`.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Annotated
from uuid import uuid4

from anyio import to_thread
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake_notices import add_owner_notices
from crewhub_loops.api.routers.attachments import UploadsDep, _boundary, file_response
from crewhub_loops.api.state import AppState, StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts import intake_api as dto
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import erase_traces, intake_erase, intake_files, write_journal
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.common import judged_last
from crewhub_loops.domain.intake_access import Host, absent
from crewhub_loops.domain.intake_erase import Removals
from crewhub_loops.domain.intake_history import Guardrails, InvalidDecisionError, Scope
from crewhub_loops.domain.intake_lead import Preview, PreviewAnswers, PreviewPlan, Prompts
from crewhub_loops.domain.intake_look import looking
from crewhub_loops.domain.intake_navigation import cannot_close, directory
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.typed_text import Typed, TypedTextRefusedError, check_typed, plain
from crewhub_loops.uploads import intake_janitor
from crewhub_loops.uploads.gate import CHARGED_MARK, GATE_MARK
from crewhub_loops.uploads.service import RateLimiter

# What a restricted person may hear about their OWN request or text; all else is `absent`
OWN_REFUSALS = frozenset({"version_conflict", "validation_error", "rate_limited", "upload_full"})

type HostOf = Callable[[AppState], Host | None]
type PreviewOf = Callable[[AppState], Preview | None]


def host_for(host: Host | HostOf | None, state: AppState) -> Host | None:
    """The one that was given, or the one this server has now."""
    return host(state) if callable(host) else host


def private(response: Response) -> None:
    """What a person reads of Intake is theirs: no cache keeps it."""
    response.headers["Cache-Control"] = "private, no-store"


def _recorded(tx: Tx) -> None:
    """Whether this change is in the record of changes. It only looks. Both halves are needed: when
    the last tally fails, the record is off at once, but this write still says that it is on."""
    if not (tx.write_journal_on and write_journal.enabled()):
        raise store.UnavailableError("The record stopped during this change")


@dataclass(frozen=True)
class Endpoint:
    app: AppState
    actor: Principal
    project_id: str
    host: Host | None
    closing: bool = False  # asked to show the requester less

    def run[T](self, call: Callable[[Intake], T], typed: list[Typed] | None = None) -> T:
        with self.service(typed) as service:
            return call(service)

    def read[T](self, call: Callable[[Intake], T]) -> T:
        """What only reads. While no change can be recorded it reads in a window that has no way to
        write, so everything stays readable."""
        if write_journal.enabled():
            return self.run(call)
        with self._answers() as host, looking(self.app.db) as tx:
            return call(Intake(tx, self.actor, self.project_id, host))

    def _stands_still(self) -> ApiError:
        """Who has a page here hears why nothing can be changed. Nobody else hears that it is on."""
        host = self.host
        if isinstance(host, IntakeHost):
            with looking(self.app.db) as tx:
                found = directory(tx, self.actor, host)
                less = self.closing and Intake(tx, self.actor, self.project_id, host).shows_ticket()
            for entry in found.projects:
                if entry.project_id == self.project_id and entry.standstill:
                    closing = less and "visibility" in entry.pages
                    said = cannot_close(self.actor) if closing else entry.standstill
                    return ApiError("unavailable", said, {"reason": "standstill"})
        return absent()

    @contextmanager
    def service(self, typed: list[Typed] | None = None) -> Iterator[Intake]:
        """Everything of one request, in one write. None is begun while it cannot be recorded, and
        when the record stopped during this very change, that change is gone whole. But what closed
        something (`Intake.closed`) is never taken back for it."""
        if self.host is not None and not write_journal.enabled():
            raise self._stands_still()
        with self._answers() as host:
            check = check_typed(typed) if typed else None
            made: list[Intake] = []

            def look(tx: Tx) -> None:
                if not made[0].closed:
                    _recorded(tx)

            with write_tx(self.app.db, self.app.bus, before_save=look) as tx, judged_last(check):
                made.append(Intake(tx, self.actor, self.project_id, host))
                yield made[0]
                # Now too, before any automation starts for a change that is lost already. The
                # ticket of an acceptance and the files of a message come after the event
                look(tx)

    @contextmanager
    def _answers(self) -> Iterator[Host]:
        """One answer to a restricted person for all that
        is not theirs: no such project, an archived one, Intake off, no role, not approved,
        somebody else's request. So nobody learns from it which projects exist, or where Intake
        is on."""
        if not self.actor.is_human or self.actor.via != "session" or self.actor.bound_user:
            raise ApiError("forbidden", "A human session is required")
        if self.host is None:
            raise absent()
        try:
            yield self.host
        except TypedTextRefusedError:
            raise  # about their own words, judged after everything else
        except store.UnavailableError:
            raise (absent() if write_journal.enabled() else self._stands_still()) from None
        except store.ConflictError:
            raise ApiError(
                "version_conflict", "Reload the current Intake request or setting"
            ) from None
        except InvalidDecisionError:
            raise ApiError(
                "conflict", "This decision requires a current, eligible review"
            ) from None
        except ValueError:
            raise ApiError("validation_error", "Invalid Intake input") from None
        except ApiError as refused:
            if self.actor.restricted and refused.code not in OWN_REFUSALS:
                raise absent() from None
            raise

    def target(self, data: dto.IntakeScopeRequest) -> Scope:
        if data.project_id != self.project_id or data.request_id.startswith("@"):
            raise ApiError("not_found", "Request not found")
        return Scope(
            self.project_id,
            data.request_id,
            data.revision,
            data.policy_revision,
            data.prompt_revision,
        )


def removals_out(
    db: Database, gone: Removals | dto.IntakeRemovalsOut, request: erase_traces.Request | None
) -> dto.IntakeRemovalsOut:
    """With whether a copy can still stand in the files of this server."""
    out = dto.IntakeRemovalsOut.model_validate(gone, from_attributes=True)
    lines = [*out.files, *([out.erased] if out.erased else [])]
    left = erase_traces.of(db)
    out.traces = bool(lines) and not (
        left.whole(max(line.at for line in lines)) and (not out.files or left.files_gone(request))
    )
    if out.files and left.failed and not left.files_gone(request):
        out.failed = "files"
    elif out.traces and (left.late or (left.failed and left.words_left)):
        out.failed = "words"
    return out


def _traces(api: Endpoint, rows: list[dto.IntakeRequestOut] | list[dto.IntakeDamagedOut]) -> None:
    for row in rows:
        row.gone = removals_out(api.app.db, row.gone, (api.project_id, row.request_id))


def _history(s: Intake) -> list[dto.IntakePolicyOut]:
    first = Guardrails(s.project_id, 0)
    return [
        dto.IntakePolicyOut(revision=0, rules=dict(first.rules), author="", published_at=None),
        *(dto.IntakePolicyOut.model_validate(p, from_attributes=True) for p in s.policy_history()),
    ]


def _prompts(service: Intake) -> Prompts:
    return Prompts(service.tx, service.actor, service.project_id, service.host)


def _answer(answer: advice.Advice, brief: advice.Brief) -> dto.IntakePreviewAnswerOut:
    findings = advice.classify(answer, brief)
    if findings:
        return dto.IntakePreviewAnswerOut(
            result="classes",
            evidence=[dto.IntakeEvidenceOut(name=k, quote=v) for k, v in findings.items()],
        )
    if advice.question_text(answer) is not None:
        return dto.IntakePreviewAnswerOut(result="ask", evidence=[])
    if type(answer) is advice.Escalation:
        return dto.IntakePreviewAnswerOut(result="escalate", evidence=[])
    return dto.IntakePreviewAnswerOut(result="invalid", evidence=[])


def _preview(
    api: Endpoint,
    body: dto.IntakePreviewRequest,
    adapter: Preview | None,
    answers: PreviewAnswers,
) -> dto.IntakePreviewOut:
    def plan(s: Intake) -> PreviewPlan:
        return _prompts(s).plan_preview(body.text, body.example, body.revision)

    before = api.run(plan, plain("description", body.text))
    if adapter is None:
        raise ApiError("unavailable", "No preview provider")
    try:
        # The adapter gets neither a transaction nor a live run. It cannot
        # record a decision or read a real request via this interface.
        draft = adapter.advise(before.lead_id, before.brief)
        current = answers.get(before, before.current)
        if current is None:
            current = adapter.advise(before.lead_id, before.current)
    except Exception:
        raise ApiError("unavailable", "Preview is unavailable") from None
    if api.run(plan) != before:
        raise ApiError("version_conflict", "Project settings changed during the preview")
    answers.save(before, before.current, current)
    answers.save(before, before.brief, draft)
    return dto.IntakePreviewOut(
        draft=_answer(draft, before.brief), current=_answer(current, before.current)
    )


def human_routes(
    host: Host | HostOf | None = None, *, preview: Preview | PreviewOf | None = None
) -> APIRouter:
    router = APIRouter(prefix="/api/intake/{project_id}", dependencies=[Depends(private)])
    answers = PreviewAnswers()

    def endpoint(
        state: StateDep, actor: Annotated[Principal, Depends(require_human)], project_id: str
    ) -> Endpoint:
        return Endpoint(state, actor, project_id, host_for(host, state))

    @router.get("/requests")
    def own(api: Annotated[Endpoint, Depends(endpoint)]) -> dto.IntakeOwnOut:
        page = api.read(
            lambda s: dto.IntakeOwnOut.model_validate(s.own_page(), from_attributes=True)
        )
        _traces(api, page.requests)
        return page

    @router.post("/requests")
    def submit(body: dto.IntakeSubmitRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.submit(uuid4().hex, body.title, body.body, body.attachment_ids),
            plain("title", body.title) + plain("description", body.body),
        )

    @router.post("/requests/{request_id}/reply")
    def reply(
        request_id: str, body: dto.IntakeReplyRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        return api.run(
            lambda s: s.reply_to(request_id, body.revision, body.body, body.attachment_ids),
            plain("answer", body.body),
        )

    @router.post("/requests/{request_id}/withdraw")
    def withdraw(request_id: str, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        """The caller's own request, while it is open. Anybody else's is `not_found`."""
        return api.run(lambda s: s.withdraw(request_id))

    @router.post("/files", status_code=201)
    async def upload(
        request: Request,
        api: Annotated[Endpoint, Depends(endpoint)],
        service: UploadsDep,
    ) -> dto.IntakeUploadOut:
        """One loose file, for a message this person is writing in this project."""
        mark = request.scope.get("state", {})
        if not mark.get(GATE_MARK):  # fail closed: the gate bounds the body and the concurrency
            raise ApiError("internal_error", "The upload gate is not installed")
        await to_thread.run_sync(api.run, Intake.may_send_files)  # before a byte is read
        if not mark.get(CHARGED_MARK):
            service.charge_attempt(api.actor, intake=True)
        received = await service.receive_intake(request.stream(), _boundary(request))
        row = await service.store_intake(
            received,
            lambda row: api.run(lambda s: s.add_file(row)),
            api.actor.id,
            known=lambda: intake_files.known(api.app.db),
        )
        return dto.IntakeUploadOut(id=row.id, filename=row.filename)

    @router.get("/requests/{request_id}/files/{attachment_id}")
    def file(
        request_id: str,
        attachment_id: str,
        api: Annotated[Endpoint, Depends(endpoint)],
        service: UploadsDep,
    ) -> StreamingResponse:
        row = api.read(lambda s: s.file(request_id, attachment_id)) or service.get(attachment_id)
        if row is None:
            raise absent()
        return file_response(service, row, download=True)

    def gone[T](api: Endpoint, call: Callable[[Intake], T]) -> T:
        left, asked = erase_traces.of(api.app.db), False
        try:
            with api.service() as s:
                left.later()  # before anybody can read the line
                said = call(s)
                left.files_left, asked = None, True  # until somebody looked at the disk
        finally:
            # Only now: it goes by the lines that were saved, so an erase that the last look
            # refused touches no file, and what was gone before is found gone again
            if asked:
                intake_janitor.finish(api.app.db, api.app.settings.uploads_dir)
        return said

    @router.post(
        "/requests/{request_id}/erase",
        status_code=204,
        response_model=None,
        responses={200: {"model": dto.IntakeStayedOut}},
    )
    def erase(
        request_id: str,
        body: dto.IntakeEraseRequest,
        api: Annotated[Endpoint, Depends(endpoint)],
    ) -> Response:
        """The words of the request, for good, and its files when asked. An admin of the project.
        204: all of it. 200: something damaged stayed, and which kinds."""
        stays = gone(
            api,
            lambda s: intake_erase.erase_request(s, request_id, body.revision, files=body.files),
        )
        if stays == intake_erase.Stayed():
            return Response(status_code=204)
        said = dto.IntakeStayedOut.model_validate(stays, from_attributes=True)
        return JSONResponse(said.model_dump(mode="json", by_alias=True))

    @router.post("/requests/{request_id}/files/{attachment_id}/remove", status_code=204)
    def remove_file(
        request_id: str,
        attachment_id: str,
        body: dto.IntakeFileRemoveRequest,
        api: Annotated[Endpoint, Depends(endpoint)],
    ) -> None:
        """One file of the request, for good. An admin of the project."""
        gone(
            api,
            lambda s: intake_erase.remove_from(s, request_id, attachment_id, body.revision),
        )

    @router.get("/inbox")
    def inbox(
        api: Annotated[Endpoint, Depends(endpoint)],
        closed: bool = False,
        before: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dto.IntakeInboxOut:
        """What is open. `closed`: a page of what ended, newest first, `before` that request."""
        page = api.read(
            lambda s: dto.IntakeInboxOut.model_validate(
                s.page(closed=closed, before=before), from_attributes=True
            )
        )
        _traces(api, [row.request for row in page.requests])
        _traces(api, page.damaged)
        for row in page.requests:
            row.classes.sort()
            if row.pending:
                row.pending.sort()
            if row.proposal:
                row.proposal.classes.sort()
        return page

    @router.post("/questions")
    def ask(body: dto.IntakeMessageRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.ask(api.target(body.scope), body.body, body.attachment_ids),
            plain("question", body.body),
        )

    @router.post("/notes")
    def note(body: dto.IntakeMessageRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.ask(api.target(body.scope), body.body, body.attachment_ids, internal=True),
            plain("comment", body.body),
        )

    @router.post("/corrections")
    def correct(body: dto.IntakeClassesRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.correct(api.target(body.scope), frozenset(body.classes), body.reason),
            plain("comment", body.reason, *body.classes),
        )

    @router.get("/corrections/{request_id}")
    def review(request_id: str, api: Annotated[Endpoint, Depends(endpoint)]) -> dto.IntakeReviewOut:
        row = api.read(
            lambda s: dto.IntakeReviewOut.model_validate(
                s.review_correction(request_id), from_attributes=True
            )
        )
        row.before.sort()
        row.after.sort()
        return row

    @router.post("/confirmations")
    def confirm(body: dto.IntakeScopeRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(lambda s: s.confirm_correction(api.target(body)))

    @router.post("/refusals")
    def refuse(body: dto.IntakeRefuseRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.refuse_correction(api.target(body.scope), body.reason),
            plain("comment", body.reason),
        )

    @router.post("/retractions")
    def retract(body: dto.IntakeScopeRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        """The caller's own open proposal, before the second person answers it."""
        return api.run(lambda s: s.retract_correction(api.target(body)))

    @router.post("/acceptances")
    def accept(body: dto.IntakeAcceptRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> str:
        with api.service() as s:
            return s.accept(api.target(body.scope), body.destination)

    @router.post("/declines")
    def decline(body: dto.IntakeDeclineRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.decline(api.target(body.scope), body.reason), plain("comment", body.reason)
        )

    @router.post("/followups")
    def moderate(
        body: dto.IntakeModerateRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        return api.run(lambda s: s.moderate(api.target(body.scope), body.reply_revision))

    @router.post("/followups/new")
    def request_from_reply(
        body: dto.IntakeModerateRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        """Written in the name of the requester: it is their reply, unchanged."""
        return api.run(
            lambda s: s.request_from_reply(api.target(body.scope), body.reply_revision, uuid4().hex)
        )

    @router.post("/followups/refuse")
    def refuse_followup(
        body: dto.IntakeRefuseReplyRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        return api.run(
            lambda s: s.refuse_followup(api.target(body.scope), body.reply_revision, body.reason),
            plain("comment", body.reason),
        )

    @router.get("/policies")
    def history(api: Annotated[Endpoint, Depends(endpoint)]) -> list[dto.IntakePolicyOut]:
        return api.read(_history)

    @router.post("/policies")
    def publish(body: dto.IntakePolicyRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.publish_policy(body.rules, body.revision), plain("description", *body.rules)
        )

    @router.get("/visibility")
    def visibility(api: Annotated[Endpoint, Depends(endpoint)]) -> dto.IntakeVisibilityOut:
        now = api.read(lambda s: s.visibility())
        return dto.IntakeVisibilityOut.model_validate(now, from_attributes=True)

    @router.put("/visibility")
    def change_visibility(
        body: dto.IntakeVisibilityRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        closing = replace(api, closing=body.visibility == "outcome")
        return closing.run(lambda s: s.set_visibility(body.visibility, body.revision, body.opened))

    @router.post("/clarifications")
    def clarify(body: dto.IntakeClassesRequest, api: Annotated[Endpoint, Depends(endpoint)]) -> int:
        return api.run(
            lambda s: s.clarify(api.target(body.scope), frozenset(body.classes), body.reason),
            plain("comment", body.reason, *body.classes),
        )

    @router.get("/prompts")
    def prompts(api: Annotated[Endpoint, Depends(endpoint)]) -> dto.IntakePromptsOut:
        versions = api.read(lambda s: _prompts(s).history())
        return dto.IntakePromptsOut(
            default_text=advice.DEFAULT_PROMPT,
            safety=advice.SAFETY,
            versions=[
                dto.IntakePromptOut.model_validate(v, from_attributes=True) for v in versions
            ],
        )

    @router.post("/prompts")
    def publish_prompt(
        body: dto.IntakePromptRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        def publish(s: Intake) -> int:
            _prompts(s).require_preview(body.text, answers)
            return _prompts(s).publish(body.text, body.revision)

        return api.run(publish, plain("description", body.text))

    @router.post("/prompts/restore")
    def restore_prompt(
        body: dto.IntakeRestoreRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> int:
        def restore(s: Intake) -> int:
            versions = _prompts(s).history()
            if body.source_revision < len(versions):
                _prompts(s).require_preview(versions[body.source_revision - 1].text, answers)
            return _prompts(s).rollback(body.source_revision, body.revision)

        return api.run(restore)

    @router.post("/prompts/preview")
    def preview_prompt(
        body: dto.IntakePreviewRequest, api: Annotated[Endpoint, Depends(endpoint)]
    ) -> dto.IntakePreviewOut:
        # Every preview asks a lead to do work
        limit: RateLimiter = api.app.services.setdefault("intake_previews", RateLimiter(20, 3600))
        if write_journal.enabled() and not limit.charge(api.actor.id):
            raise ApiError("rate_limited", "Too many previews this hour. Try again later.")
        adapter = preview(api.app) if callable(preview) else preview
        return _preview(api, body, adapter, answers)

    add_owner_notices(router, lambda state: host_for(host, state))
    return router
