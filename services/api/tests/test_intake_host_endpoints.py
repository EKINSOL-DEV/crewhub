"""Call the unmounted Intake endpoints with core authorization and an in-memory provider."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import Endpoint, human_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts import intake_api as dto
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_service, plugin_receipts
from crewhub_loops.domain.intake_lead import Lead, Run
from crewhub_loops.domain.plugin_intake_host import OwnerNotice
from crewhub_loops.domain.tx import write_tx
from test_intake_lead import COPY, LEAD
from test_intake_service import ADMIN, OTHER, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import change_roles, mount
from test_plugin_permissions import _switch


def enabled(app: AppState) -> None:
    with write_tx(app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")


def test_triage_endpoint_enforces_real_approval_and_only_the_reviewed_destination(
    app: AppState,
) -> None:
    enabled(app)
    host, _ = mount(app)
    routes = SimpleNamespace(
        **{r.name: r.endpoint for r in human_routes(host).routes if isinstance(r, APIRoute)}
    )
    submitter = Endpoint(app, REQUESTER, PROJECT, host)
    worker = replace(submitter, actor=TRIAGER)
    body = dto.IntakeSubmitRequest(title="New heading", body="Replace the heading")
    assert routes.submit(body, submitter) == 1
    # Reading own requests needs a distinct permission even when submit was allowed.
    with pytest.raises(ApiError, match="not_found"):
        routes.own(submitter)
    [item] = routes.inbox(worker).requests
    run = Run(worker.target(item.scope), LEAD.id)
    scoped = replace(host, resolve_run=lambda *_: run)
    with write_tx(app.db) as tx:
        assert Lead(tx, LEAD, run, scoped).input().data.body == body.body
    with write_tx(app.db) as tx:
        assert Lead(tx, LEAD, run, scoped).record(COPY) == 2
    [item] = routes.inbox(worker).requests
    with pytest.raises(ApiError, match="forbidden"):
        routes.accept(dto.IntakeAcceptRequest(scope=item.scope, destination="backlog"), worker)
    assert not app.db.query("SELECT 1 FROM tickets")
    accepted = dto.IntakeAcceptRequest(scope=item.scope, destination="planned")
    assert routes.accept(accepted, worker) == "AL-1"
    assert [row["status"] for row in app.db.query("SELECT status FROM tickets")] == ["planned"]


def test_withdrawal_during_preview_blocks_the_result_and_private_notice_read(
    app: AppState,
) -> None:
    enabled(app)
    host, request = mount(app)

    class Preview:
        def advise(self, lead: str, brief: advice.Brief) -> advice.Findings:
            assert lead == LEAD.id and brief.data == advice.RequestText("Spelling", "Fix a heading")
            if brief.prompt == "Review wording":  # the draft comes first, then the current text
                plugin_receipts.record(
                    app, ADMIN, request, decision="withdraw", expected_revision=2
                )
            return COPY

    routes = SimpleNamespace(
        **{
            r.name: r.endpoint
            for r in human_routes(host, preview=Preview()).routes
            if isinstance(r, APIRoute)
        }
    )
    admin = Endpoint(app, ADMIN, PROJECT, host)
    version = dto.IntakePromptRequest(revision=0, text=advice.DEFAULT_PROMPT)
    assert routes.publish_prompt(version, admin) == 1
    assert host.notices(ADMIN, PROJECT, "prompt") == (OwnerNotice(PROJECT, "prompt", 1),)
    body = dto.IntakePreviewRequest(revision=1, text="Review wording", example="copy")
    with pytest.raises(ApiError, match="owner opt-in"):
        routes.preview_prompt(body, admin)
    with pytest.raises(ApiError, match="owner opt-in"):
        host.notices(ADMIN, PROJECT, "prompt")
    [row] = app.db.query("SELECT COUNT(*) AS n FROM p_intake_history")
    assert row["n"] == 1


def answer(api: Endpoint, name: str) -> tuple[str, int, str, object]:
    """Status, code, text and detail: all of what a person can see of a refusal."""
    calls = {
        "own": lambda s: s.own(),
        "submit": lambda s: s.submit("r1", "Title", "Text"),
        "reply": lambda s: s.reply_to("r1", 1, "Text"),
    }
    with pytest.raises(ApiError) as refused:
        api.run(calls[name])
    return refused.value.code, refused.value.status, refused.value.message, refused.value.detail


@pytest.mark.parametrize("name", ["own", "submit", "reply"])
def test_a_requester_cannot_tell_a_project_without_intake_from_one_that_does_not_exist(
    app: AppState, name: str
) -> None:
    host, _ = mount(app, additional=("read_own",))
    here = Endpoint(app, REQUESTER, PROJECT, host)
    assert here.run(lambda s: s.own()) == ()
    missing = answer(replace(here, project_id="pr_nowhere"), name)
    assert missing[:3] == ("not_found", 404, "Project not found")
    assert answer(replace(here, host=None), name) == missing
    with write_tx(app.db) as tx:  # no longer a requester here
        change_roles(tx, REQUESTER.id)
    assert answer(here, name) == missing
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    assert answer(here, name) == missing
    assert answer(replace(here, actor=TRIAGER), name) == missing
    with write_tx(app.db) as tx:
        tx.execute("UPDATE projects SET archived_at='t' WHERE id='pr_1'")
    assert answer(here, name) == missing


def test_a_requester_sees_only_their_own_requests_and_public_answers(app: AppState) -> None:
    host, _ = mount(app, additional=("read_own",))
    mine, theirs = Endpoint(app, REQUESTER, PROJECT, host), Endpoint(app, OTHER, PROJECT, host)
    worker = Endpoint(app, TRIAGER, PROJECT, host)
    mine.run(lambda s: s.submit("r1", "Mine", "My text"))
    theirs.run(lambda s: s.submit("r2", "Theirs", "Their text"))
    worker.run(lambda s: s.ask(s.triage("r1").scope, "Not for the requester", internal=True))
    worker.run(lambda s: s.ask(s.triage("r1").scope, "Which page?"))
    routes = SimpleNamespace(
        **{r.name: r.endpoint for r in human_routes(host).routes if isinstance(r, APIRoute)}
    )
    [seen] = routes.own(mine).requests
    text = seen.model_dump_json()
    assert "Which page?" in text and "Mine" in text
    assert "Not for the requester" not in text and "Their" not in text
    # Somebody else's request answers as one that does not exist
    other = [
        pytest.raises(ApiError, mine.run, lambda s, r=r: s.reply_to(r, 1, "Text")).value
        for r in ("r2", "r-none")
    ]
    assert other[0].code == other[1].code == "not_found"
    assert other[0].message == other[1].message


def test_one_person_sends_a_limited_number_of_requests_a_day(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(intake_service, "REQUESTS_A_DAY", 2)
    host, _ = mount(app)
    mine = Endpoint(app, REQUESTER, PROJECT, host)
    for i in range(2):
        mine.run(lambda s, i=i: s.submit(f"r{i}", "Title", "Text"))
    with pytest.raises(ApiError) as refused:
        mine.run(lambda s: s.submit("r2", "Title", "Text"))
    assert (refused.value.code, refused.value.status) == ("rate_limited", 429)
    Endpoint(app, OTHER, PROJECT, host).run(lambda s: s.submit("r3", "Title", "Text"))
    monkeypatch.setattr(intake_service, "iso_after", lambda _: "9999")  # a day later
    mine.run(lambda s: s.submit("r4", "Title", "Text"))
