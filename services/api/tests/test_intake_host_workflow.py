"""Server-filtered navigation, lead invitations and Intake handlers without mounting routes."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import Response

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import Endpoint
from crewhub_loops.api.intake_application import application_routes
from crewhub_loops.api.security import _walk
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts import intake_api as dto
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.domain.intake_advice import DEFAULT_PROMPT
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.plugin_intake_runs import OfflineRuns
from crewhub_loops.domain.plugin_permissions import AccessRequest
from test_intake_host_endpoints import enabled
from test_intake_lead import COPY, LEAD
from test_intake_service import ADMIN, PROJECT, REQUESTER, SECOND, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import mount

type Workflow = tuple[SimpleNamespace, IntakeHost, AccessRequest, OfflineRuns]


@pytest.fixture
def workflow(app: AppState) -> Workflow:
    enabled(app)
    host, proposal = mount(app, additional=("read_own", "sensitive_review", "reclassify"))
    routes = SimpleNamespace(**{r.name: r.endpoint for r in _walk(application_routes(host).routes)})
    return routes, host, proposal, OfflineRuns(host)


def test_failed_lead_needs_both_people_before_the_reviewed_board_destination(
    app: AppState, workflow: Workflow
) -> None:
    routes, host, _, runs = workflow
    requester = Endpoint(app, REQUESTER, PROJECT, host)
    triage = replace(requester, actor=TRIAGER)
    reviewer = replace(requester, actor=SECOND)
    assert routes.submit(dto.IntakeSubmitRequest(title="Heading", body="New text"), requester) == 1
    [own] = routes.own(requester).requests
    assert runs.failed(LEAD, runs.offer(LEAD, PROJECT, own.request_id)) == 2
    [item] = routes.inbox(triage).requests
    assert item.lead_state == "lead_failed"
    assert (
        routes.clarify(
            dto.IntakeClassesRequest(scope=item.scope, classes=["copy"], reason="Wording only"),
            triage,
        )
        == 3
    )
    [link] = routes.navigation(app, SECOND).projects
    assert link.review_targets == [own.request_id] and not link.pages
    original = routes.review(own.request_id, reviewer)
    with pytest.raises(ApiError, match="conflict"):
        routes.accept(dto.IntakeAcceptRequest(scope=original.scope, destination="planned"), triage)
    assert not app.db.query("SELECT 1 FROM tickets")
    assert routes.confirm(original.scope, reviewer) == 4
    [item] = routes.inbox(triage).requests
    [board] = routes.navigation(app, TRIAGER).projects
    assert board.destinations == ["planned"]
    accepted = routes.accept(
        dto.IntakeAcceptRequest(scope=item.scope, destination=board.destinations[0]), triage
    )
    assert accepted == own.view.key == "AL-1"
    [personal_view] = routes.own(requester).requests
    assert personal_view.view.outcome.status == "accepted"
    assert "Wording only" not in str(personal_view.dump())


def test_withdrawal_invalidates_inflight_lead_and_previously_visible_pages(
    app: AppState, workflow: Workflow
) -> None:
    routes, host, approval, runs = workflow
    requester = Endpoint(app, REQUESTER, PROJECT, host)
    owner = replace(requester, actor=ADMIN)
    [personal] = routes.navigation(app, REQUESTER).projects
    assert personal.pages == ["requests"] and personal.can_submit
    routes.publish_prompt(dto.IntakePromptRequest(revision=0, text=DEFAULT_PROMPT), owner)
    routes.submit(dto.IntakeSubmitRequest(title="Heading", body="Fix a heading"), requester)
    [own] = routes.own(requester).requests
    ticket = runs.offer(LEAD, PROJECT, own.request_id)
    assert ticket.brief.prompt == DEFAULT_PROMPT
    [settings] = routes.navigation(app, ADMIN).projects
    assert "notices" in settings.pages
    assert routes.owner_notices(app, ADMIN, PROJECT, Response(), "prompt").revisions == [1]
    plugin_receipts.record(app, ADMIN, approval, decision="withdraw", expected_revision=2)
    for actor in (ADMIN, REQUESTER):
        assert not routes.navigation(app, actor).projects
    with pytest.raises(ApiError, match="not_found: Project not found"):
        routes.own(requester)
    with pytest.raises(ApiError, match="owner opt-in"):
        runs.record(LEAD, ticket, COPY)
    with pytest.raises(ApiError, match="owner opt-in"):
        routes.owner_notices(app, ADMIN, PROJECT, Response(), "prompt")
    assert not app.db.query("SELECT 1 FROM tickets")
