"""CL-853: every road on which Intake writes asks who may do it, in the transaction that writes.

`role_asks.look_back` watches these roads like all others. Here each of them is really travelled:
a new road of Intake makes this red until it stands here too."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from anyio import to_thread
from fastapi.routing import APIRoute

from crewhub_loops.api import intake
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import Endpoint, human_routes
from crewhub_loops.api.intake_lead import lead_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import caller
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.contracts import intake_api as dto
from crewhub_loops.contracts import intake_lead as lead_dto
from crewhub_loops.domain import intake_store, role_asks
from crewhub_loops.domain.intake_access import Session
from crewhub_loops.domain.intake_advice import DEFAULT_PROMPT
from crewhub_loops.domain.intake_desk import LeadDesk
from crewhub_loops.domain.intake_lead import Prompts
from crewhub_loops.domain.plugin_intake_runs import LeadRuns
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.uploads.gate import GATE_MARK
from crewhub_loops.uploads.service import AttachmentRow
from test_intake_lead import LEAD, Authority
from test_intake_service import ADMIN, PROJECT, REQUESTER, SECOND, TRIAGER, prepare_intake
from test_plugin_intake_host import app as app
from test_plugin_intake_runs import setup

PREFIX = "/api/intake/{project_id}"
ROADS = {road for road in catalogue.ROADS if road[1].startswith("/api/intake/")}
LEADS = {road for road in ROADS if "/lead/" in road[1]}
SAVES_NOTHING = {("POST", f"{PREFIX}/lead/next")}  # the brief is kept in memory until its answer


# A right of the installation, so only this file looks whether they ask.
NOT_WATCHED = {
    ("POST", f"{PREFIX}/policies"),
    ("POST", f"{PREFIX}/prompts"),
    ("POST", f"{PREFIX}/prompts/restore"),
}


class Walk:
    """Every road that was travelled, with what its transactions did."""

    def __init__(self, routes: list[Any]) -> None:
        self.routes = {
            (method, r.path): r.endpoint
            for r in routes
            if isinstance(r, APIRoute)
            for method in r.methods
        }
        self.done: set[tuple[str, str]] = set()

    def __call__(self, method: str, path: str, *args: Any, **more: Any) -> Any:
        road, seen = (method, PREFIX + path), caller.Seen()
        token = caller.seen.set(seen)
        try:
            got = self.routes[road](*args, **more)
            got = asyncio.run(got) if asyncio.iscoroutine(got) else got
        finally:
            caller.seen.reset(token)
        assert seen.wrote == (road not in SAVES_NOTHING), road
        assert not seen.forgot, road
        self.done.add(road)
        return got


@pytest.fixture
def api(project_db: Any) -> Endpoint:
    prepare_intake(project_db)
    state = SimpleNamespace(services={}, db=project_db, bus=None)
    return Endpoint(state, REQUESTER, PROJECT, Authority())  # type: ignore[arg-type]


class Uploads:
    """The upload without bytes: only the row is written."""

    async def receive_intake(self, *_: Any) -> None: ...

    def charge_attempt(self, *_: Any, **__: Any) -> None: ...

    async def store_intake(
        self, _: Any, add: Callable[..., None], uploader: str, *, known: Any = None
    ) -> AttachmentRow:
        row = AttachmentRow(
            "at_1", None, uploader, "a.txt", "text/plain", 1, None, None, "k", intake=True
        )
        await to_thread.run_sync(add, row, "0" * 64)
        return row


def test_every_writing_road_of_intake_asks(api: Endpoint, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intake, "_boundary", lambda _: b"")
    # No disk and no timer: what is taken away after the write that erased is not of this test.
    monkeypatch.setattr(intake.erase_traces.Traces, "later", lambda _: None)
    monkeypatch.setattr(intake.intake_janitor, "finish", lambda *_: None)
    api.app.settings = SimpleNamespace(uploads_dir=None)  # type: ignore[assignment]
    routes = human_routes().routes
    walk, read = Walk(routes), SimpleNamespace(**{r.name: r.endpoint for r in routes})  # type: ignore[attr-defined]
    triager, second, admin = (replace(api, actor=who) for who in (TRIAGER, SECOND, ADMIN))
    with write_tx(api.app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")

    def scope(request_id: str) -> Any:
        return next(
            i.scope for i in read.inbox(triager).requests if i.scope.request_id == request_id
        )

    def request(kind: str = "", files: tuple[str, ...] = (), **advice: Any) -> str:
        """A new request; `kind` is what the lead said of it."""
        known = {r.request_id for r in read.own(api).requests}
        sent = dto.IntakeSubmitRequest(title="T", body="Heading", attachment_ids=list(files))
        walk("POST", "/requests", sent, api)
        [new] = [r.request_id for r in read.own(api).requests if r.request_id not in known]
        if kind:
            with write_tx(api.app.db) as tx:
                intake_store.append(tx, PROJECT, new, 1, kind, "leader", advice)
        return str(new)

    versions = {"request_revision": 1, "policy_revision": 0, "prompt_revision": 0}
    upload = SimpleNamespace(scope={"state": {GATE_MARK: True}}, stream=lambda: None, headers={})
    walk("POST", "/files", upload, api, Uploads())

    talk = request()
    walk("POST", "/notes", dto.IntakeMessageRequest(scope=scope(talk), body="Note"), triager)
    walk("POST", "/questions", dto.IntakeMessageRequest(scope=scope(talk), body="Which?"), triager)
    shown = next(r for r in read.own(api).requests if r.request_id == talk)
    reply = dto.IntakeReplyRequest(revision=shown.view.revision, body="Home")
    walk("POST", "/requests/{request_id}/reply", talk, reply, api)

    failed = request("escalate", reason="failure")
    words = {"classes": ["copy"], "reason": "Only words"}
    walk("POST", "/clarifications", dto.IntakeClassesRequest(scope=scope(failed), **words), triager)

    good, bad = (request("assess", classes=["database"], **versions) for _ in range(2))
    for one in (good, bad):
        proposal = dto.IntakeClassesRequest(scope=scope(one), **words)
        walk("POST", "/corrections", proposal, triager)
    walk("POST", "/confirmations", read.review(good, second).scope, second)
    no = dto.IntakeRefuseRequest(scope=read.review(bad, second).scope, reason="It is not")
    walk("POST", "/refusals", no, second)
    walk("POST", "/declines", dto.IntakeDeclineRequest(scope=scope(bad), reason="No"), triager)
    back = request("assess", classes=["database"], **versions)
    proposal = dto.IntakeClassesRequest(scope=scope(back), **words)
    walk("POST", "/corrections", proposal, triager)
    walk("POST", "/retractions", read.review(back, second).scope, triager)
    walk("POST", "/requests/{request_id}/withdraw", back, api)
    yes = dto.IntakeAcceptRequest(scope=scope(good), destination="planned")
    walk("POST", "/acceptances", yes, triager)
    shown = next(r for r in read.own(api).requests if r.request_id == good)
    more = dto.IntakeReplyRequest(revision=shown.view.revision, body="And this")
    at = walk("POST", "/requests/{request_id}/reply", good, more, api)
    follow = dto.IntakeModerateRequest(scope=scope(good), reply_revision=at)
    walk("POST", "/followups", follow, triager)

    def replied(body: str) -> dict[str, Any]:
        shown = next(r for r in read.own(api).requests if r.request_id == good)
        more = dto.IntakeReplyRequest(revision=shown.view.revision, body=body)
        at = walk("POST", "/requests/{request_id}/reply", good, more, api)
        return {"scope": scope(good), "reply_revision": at}

    def now() -> tuple[int, bool]:
        """How many requests there are, and whether a reply to this one still waits."""
        waits = any(i.scope.request_id == good for i in read.inbox(triager).requests)
        return len(read.own(api).requests), waits

    before, _ = now()
    other = dto.IntakeModerateRequest(**replied("Something else"))
    assert now() == (before, True)
    walk("POST", "/followups/new", other, triager)
    assert now() == (before + 1, False)
    never = dto.IntakeRefuseReplyRequest(**replied("And that"), reason="Not this year")
    assert now() == (before + 1, True)
    walk("POST", "/followups/refuse", never, triager)
    assert now() == (before + 1, False)

    walk("POST", "/prompts", dto.IntakePromptRequest(revision=0, text=DEFAULT_PROMPT), admin)
    with write_tx(api.app.db) as tx:
        Prompts(tx, ADMIN, PROJECT, api.host).publish("Second", 1)
    walk("POST", "/prompts/restore", dto.IntakeRestoreRequest(revision=2, source_revision=1), admin)
    walk("POST", "/policies", dto.IntakePolicyRequest(revision=0, rules={"ui": "refuse"}), admin)
    seen = dto.IntakeVisibilityRequest(revision=0, visibility="outcome")
    walk("PUT", "/visibility", seen, admin)

    gone, path = request(files=("at_1",)), "/requests/{request_id}"
    once = dto.IntakeFileRemoveRequest(revision=1)
    walk("POST", f"{path}/files/{{attachment_id}}/remove", gone, "at_1", once, admin)
    walk("POST", f"{path}/erase", gone, dto.IntakeEraseRequest(revision=1, files=True), admin)
    assert walk.done == ROADS - LEADS
    assert {road for road in ROADS if not role_asks.must_ask(*road)} == NOT_WATCHED


def test_both_roads_of_the_lead_ask(app: AppState) -> None:
    host, _ = setup(app)
    desk = LeadDesk(LeadRuns(host))
    walk = Walk(lead_routes(desk).routes)
    run = walk("POST", "/lead/next", PROJECT, LEAD, desk).run
    answer = lead_dto.IntakeLeadAnswerRequest(result="escalate")
    walk("POST", "/lead/runs/{run_id}", PROJECT, run.run_id, answer, LEAD, desk)
    assert walk.done == LEADS


def test_a_road_of_intake_that_forgets_its_question_is_noticed(
    api: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Session, "require", lambda *_, **__: None)
    walk = Walk(human_routes().routes)
    with pytest.raises(AssertionError, match="/requests"):
        walk("POST", "/requests", dto.IntakeSubmitRequest(title="T", body="Heading"), api)


def test_a_no_of_intake_itself_is_no_question_that_was_answered(project_db: Any) -> None:
    """Whoever catches that no and writes after it has asked nobody."""
    prepare_intake(project_db)
    no: Any = SimpleNamespace(permits=lambda *_, **__: False)
    with write_tx(project_db) as tx:
        with pytest.raises(ApiError):
            Session(tx, TRIAGER, PROJECT, no).require("intake.ask")
        assert not tx.asked
        Session(tx, ADMIN, PROJECT, no).require("intake.erase")  # Intake has no say in this one
        assert tx.asked
