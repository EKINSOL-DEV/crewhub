"""The lead's road: one brief out, one answer back, and never a decision."""

import gc
import threading
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import Endpoint, human_routes
from crewhub_loops.api.intake_lead import lead_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts import intake_api as human
from crewhub_loops.contracts import intake_lead as dto
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import plugin_intake_runs
from crewhub_loops.domain.intake_desk import LeadDesk
from crewhub_loops.domain.intake_lead import EXAMPLES
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_runs import LeadRuns
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import intake_package
from crewhub_loops.timeutil import parse_iso
from test_intake_lead import COPY, LEAD
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import change_roles, mount
from test_plugin_intake_runs import setup


def routes(desk: LeadDesk) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            r.name: partial(r.endpoint, desk=desk)
            for r in lead_routes(desk).routes
            if isinstance(r, APIRoute)
        }
    )


def test_a_lead_reads_one_request_and_a_person_still_decides(app: AppState) -> None:
    host, _ = setup(app)
    api = routes(LeadDesk(LeadRuns(host)))
    for wrong in (ADMIN, replace(LEAD, id="another")):
        with pytest.raises(ApiError, match="forbidden"):
            api.next_run(PROJECT, wrong)
    run = api.next_run(PROJECT, LEAD).run
    assert (run.request.title, run.request.body) == ("Spelling", "Fix a heading")
    assert run.safety == advice.SAFETY
    gc.collect()
    assert api.next_run(PROJECT, LEAD).run is None  # one attempt, also when nobody answers
    good = dto.IntakeLeadAnswerRequest(
        result="classes", evidence=[{"name": "copy", "quote": "heading"}]
    )
    with pytest.raises(ApiError, match="no longer waiting"):
        api.answer(PROJECT, "guessed", good, LEAD)
    assert api.answer(PROJECT, run.run_id, good, LEAD).saved
    with pytest.raises(ApiError, match="no longer waiting"):
        api.answer(PROJECT, run.run_id, good, LEAD)
    with write_tx(app.db) as tx:
        item = Intake(tx, TRIAGER, PROJECT, host).triage("r1")
        assert item.lead_state == "review" and item.classes == {"copy"}
        assert not tx.query("SELECT 1 FROM tickets")


@pytest.mark.parametrize(
    ("body", "state"),
    [
        ({"result": "classes", "evidence": [{"name": "copy", "quote": "never said"}]}, "clarify"),
        ({"result": "classes"}, "clarify"),
        ({"result": "ask", "question": "Which heading?"}, "asked"),
        ({"result": "escalate"}, "escalated"),
        ({"result": "failed"}, "lead_failed"),
    ],
)
def test_every_other_answer_leaves_the_request_with_people(
    app: AppState, body: dict[str, object], state: str
) -> None:
    host, _ = setup(app)
    api = routes(LeadDesk(LeadRuns(host)))
    run = api.next_run(PROJECT, LEAD).run
    api.answer(PROJECT, run.run_id, dto.IntakeLeadAnswerRequest.model_validate(body), LEAD)
    with write_tx(app.db) as tx:
        assert Intake(tx, TRIAGER, PROJECT, host).triage("r1").lead_state == state


@pytest.mark.parametrize("call", ["any page of Intake", "a preview", "a late answer", "a lead"])
def test_a_lapsed_request_leaves_the_memory_at_any_next_call(
    app: AppState, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    host, _ = setup(app)
    desk = LeadDesk(LeadRuns(host), preview_seconds=0)
    monkeypatch.setitem(app.services, intake_package.DESK, desk)
    work = desk.next(LEAD, PROJECT)
    assert work is not None
    intake_package.current_host(app)
    assert list(desk._held) == [work.run_id]  # still in time
    deadline = parse_iso(store.history(app.db, PROJECT, "r1")[0].created_at) + advice.TIMEOUT
    monkeypatch.setattr(plugin_intake_runs, "utcnow", lambda: deadline)
    if call == "any page of Intake":
        intake_package.current_host(app)
    elif call == "a preview":
        with pytest.raises(store.UnavailableError):
            desk.advise("another", work.brief)
    elif call == "a late answer":
        with pytest.raises(store.ConflictError):
            desk.answer(LEAD, PROJECT, work.run_id, COPY)
    else:  # also one that is refused
        with pytest.raises(ApiError, match="forbidden"):
            desk.next(replace(LEAD, id="another"), PROJECT)
    assert not desk._held


def test_a_preview_reaches_the_lead_and_is_stored_nowhere(app: AppState) -> None:
    host, _ = setup(app)
    desk = LeadDesk(LeadRuns(host), preview_seconds=5)
    brief = advice.Brief("Draft", advice.RequestText("Spelling", "Fix a heading"), ("copy",))
    got: list[object] = []
    asked = threading.Thread(target=lambda: got.append(desk.advise(LEAD.id, brief)))
    asked.start()
    while LEAD.id not in desk._previews:
        pass
    work = desk.next(LEAD, PROJECT)
    assert work is not None and work.brief is brief
    desk.answer(LEAD, PROJECT, work.run_id, COPY)
    asked.join(5)
    assert got == [COPY]
    assert len(store.history(app.db, PROJECT, "r1")) == 1
    with pytest.raises(store.UnavailableError):  # nobody runs the lead's command
        LeadDesk.advise(LeadDesk(desk._runs, preview_seconds=0), LEAD.id, brief)


def test_edited_instructions_go_out_only_after_a_preview_of_every_example(app: AppState) -> None:
    host, _ = setup(app)

    class Lead:
        def advise(self, lead: str, brief: advice.Brief) -> advice.Advice:
            return advice.Escalation()

    api = {r.name: r.endpoint for r in human_routes(host, preview=Lead()).routes}  # type: ignore[attr-defined]
    admin = Endpoint(app, ADMIN, PROJECT, host)
    edited = human.IntakePromptRequest(revision=0, text="Edited")
    for example in EXAMPLES:
        with pytest.raises(ApiError, match="Preview"):
            api["publish_prompt"](edited, admin)
        body = human.IntakePreviewRequest(revision=0, text="Edited", example=example)
        assert api["preview_prompt"](body, admin).draft.result == "escalate"
    with pytest.raises(ApiError, match="Preview"):
        api["publish_prompt"](human.IntakePromptRequest(revision=0, text="Edited more"), admin)
    assert api["publish_prompt"](edited, admin) == 1


def test_the_brief_holds_one_request_and_no_internal_note(app: AppState) -> None:
    host, _ = setup(app)
    with write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Other title", "Other text")
        triage = Intake(tx, TRIAGER, PROJECT, host)
        triage.ask(triage.triage("r1").scope, "Internal words", internal=True)
    api = routes(LeadDesk(LeadRuns(host)))
    briefs = [api.next_run(PROJECT, LEAD).run.model_dump_json() for _ in range(2)]
    assert "Internal" not in "".join(briefs)
    assert [("Other" in b, "heading" in b) for b in sorted(briefs, key=lambda b: "Other" in b)] == [
        (False, True),
        (True, False),
    ]


@pytest.mark.parametrize(
    "question",
    [
        "See https://x.test",
        "See x.test now",
        "Write a@b",
        "One\u200btwo",
        "One\ttwo",
        "\u202eback",
        "x" * 501,
        "Is it 203.0.113.7",
        "See http:/203",
        "See example\u3002com",
        "See example\uff0ecom",
        "Call 0470 12 34 56",
        "Call 04,70,'12',34,56",
        "One\ufe0f",
        "One\u3164two",
        "One\u2800two",
        "One\u034ftwo",
        "Use `this`",
    ],
)
def test_a_question_with_a_link_or_something_invisible_goes_to_a_person(question: str) -> None:
    assert advice.question_text(advice.Question(question)) is None


@pytest.mark.parametrize(
    "question",
    [
        "Which heading?",
        "Do you mean the \u201cSave\u201d button (page 2)?",
        "Is versie 2.5 v\u00f3\u00f3r mei goed?",
    ],
)
def test_an_ordinary_question_is_sent_as_it_is(question: str) -> None:
    assert advice.question_text(advice.Question(question)) == question


def test_the_lead_asks_three_times_and_the_triagers_see_it(app: AppState) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db) as tx:
        change_roles(tx, LEAD.id, "lead_triage")
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Spelling", "Fix a heading")
    api = routes(LeadDesk(LeadRuns(host)))
    ask = dto.IntakeLeadAnswerRequest(result="ask", question="Which heading?")
    for turn in range(4):
        api.answer(PROJECT, api.next_run(PROJECT, LEAD).run.run_id, ask, LEAD)
        with write_tx(app.db) as tx:
            item = Intake(tx, TRIAGER, PROJECT, host).triage("r1")
            assert item.lead_state == ("asked" if turn < 3 else "escalated")
            assert "Which heading?" in repr(item)
            if turn < 3:
                revision = len(store.history(tx, PROJECT, "r1"))
                Intake(tx, REQUESTER, PROJECT, host).reply_to("r1", revision, "The first")
