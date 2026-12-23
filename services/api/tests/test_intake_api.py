"""Call dormant endpoints in memory. No HTTP, mounted application or production provider."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import Endpoint, human_routes
from crewhub_loops.contracts import intake_api as dto
from crewhub_loops.domain import intake_store
from crewhub_loops.domain.tx import write_tx
from test_intake_service import (
    ADMIN,
    OTHER,
    PROJECT,
    REQUESTER,
    SECOND,
    TRIAGER,
    Host,
    prepare_intake,
)


@pytest.fixture(scope="module")
def routes():
    return SimpleNamespace(**{r.name: r.endpoint for r in human_routes().routes})


@pytest.fixture
def api(project_db):
    prepare_intake(project_db)
    return Endpoint(
        SimpleNamespace(services={}, db=project_db, bus=None), REQUESTER, PROJECT, Host()
    )


FORM = dto.IntakeSubmitRequest(title="New heading", body="Replace the heading")


def assess(api, request_id, name):
    with write_tx(api.app.db) as tx:
        intake_store.append(
            tx,
            PROJECT,
            request_id,
            1,
            "assess",
            "leader",
            {"classes": [name], "request_revision": 1, "policy_revision": 0, "prompt_revision": 0},
        )


def test_human_requests_have_separate_messages_and_notes_in_the_same_project(api, routes):
    assert routes.submit(FORM, api) == 1
    [own] = routes.own(api).requests
    assert routes.own(replace(api, actor=OTHER)).requests == []
    with pytest.raises(ApiError) as wrong:
        routes.reply(
            own.request_id,
            dto.IntakeReplyRequest(revision=1, body="Wrong owner"),
            replace(api, actor=OTHER),
        )
    assert wrong.value.code == "not_found"
    triager = replace(api, actor=TRIAGER)
    [item] = routes.inbox(triager).requests
    assert routes.note(dto.IntakeMessageRequest(scope=item.scope, body="Internal"), triager) == 2
    [updated] = routes.inbox(triager).requests
    assert updated.notes[0].body == "Internal"
    assert (
        routes.ask(dto.IntakeMessageRequest(scope=updated.scope, body="Which page?"), triager) == 3
    )
    [own] = routes.own(api).requests
    assert list(m.body for m in own.messages) == ["Which page?"]
    assert set(own.dump()) == {
        "requestId",
        "view",
        "body",
        "files",
        "messages",
        "reason",
        "ticket",
    }
    with pytest.raises(ApiError) as stale:
        routes.reply(own.request_id, dto.IntakeReplyRequest(revision=1, body="Home"), api)
    assert stale.value.code == "version_conflict"
    assert (
        routes.reply(
            own.request_id, dto.IntakeReplyRequest(revision=own.view.revision, body="Home"), api
        )
        == 4
    )


def test_decision_is_bound_to_the_actual_status_and_second_reviewer(api, routes):
    routes.submit(FORM, api)
    [own] = routes.own(api).requests
    assess(api, own.request_id, "database")
    triager, second = replace(api, actor=TRIAGER), replace(api, actor=SECOND)
    [item] = routes.inbox(triager).requests
    routes.correct(
        dto.IntakeClassesRequest(scope=item.scope, classes=["copy"], reason="Only wording"), triager
    )
    change = routes.review(own.request_id, second)
    assert change.before == ["database"] and change.after == ["copy"]
    assert routes.confirm(change.scope, second) == 4
    [item] = routes.inbox(triager).requests
    api.host.destinations = ("backlog",)
    api.host.ready = False
    with pytest.raises(ApiError) as inactive:
        routes.accept(dto.IntakeAcceptRequest(scope=item.scope, destination="backlog"), triager)
    assert inactive.value.code == "forbidden"
    api.host.ready = True
    with pytest.raises(ApiError) as refused:
        routes.accept(dto.IntakeAcceptRequest(scope=item.scope, destination="planned"), triager)
    assert refused.value.code == "forbidden"
    with pytest.raises(ApiError):
        routes.accept(
            dto.IntakeAcceptRequest(
                scope=item.scope.model_copy(update={"project_id": "elsewhere"}),
                destination="backlog",
            ),
            triager,
        )
    assert (
        routes.accept(dto.IntakeAcceptRequest(scope=item.scope, destination="backlog"), triager)
        == "AL-1"
    )
    assert routes.inbox(triager).requests == []
    [accepted] = routes.own(api).requests
    assert accepted.ticket.key == "AL-1"
    routes.reply(own.request_id, dto.IntakeReplyRequest(revision=5, body="Follow-up"), api)
    [waiting] = routes.inbox(triager).requests
    assert waiting.waiting_moderation == [6] and not routes.own(api).requests[0].ticket.followups
    routes.moderate(dto.IntakeModerateRequest(scope=waiting.scope, reply_revision=6), triager)
    assert routes.own(api).requests[0].ticket.followups[0].body == "Follow-up"


def test_only_inbox_readers_get_approved_messages_on_the_original_ticket(api, routes):
    routes.submit(FORM, api)
    [own] = routes.own(api).requests
    assess(api, own.request_id, "copy")
    triager = replace(api, actor=TRIAGER)
    [item] = routes.inbox(triager).requests
    routes.note(dto.IntakeMessageRequest(scope=item.scope, body="Internal"), triager)
    [item] = routes.inbox(triager).requests
    routes.accept(dto.IntakeAcceptRequest(scope=item.scope, destination="planned"), triager)
    ticket = api.app.db.query_one("SELECT id FROM tickets WHERE project_id=?", (PROJECT,))["id"]
    routes.reply(own.request_id, dto.IntakeReplyRequest(revision=4, body="First"), api)
    routes.reply(own.request_id, dto.IntakeReplyRequest(revision=5, body="Still private"), api)
    assert routes.ticket_followups(ticket, triager) == []
    [item] = routes.inbox(triager).requests
    routes.moderate(dto.IntakeModerateRequest(scope=item.scope, reply_revision=5), triager)
    [visible] = routes.ticket_followups(ticket, triager)
    assert visible.body == "First" and visible.revision == 1
    assert set(visible.dump()) == {"author", "body", "revision", "files"}
    assert routes.ticket_followups("another", triager) == []
    for denied, answer in (
        (api, "not_found: Project not found"),
        (replace(api, actor=SECOND), "forbidden"),
        (replace(triager, actor=replace(TRIAGER, restricted=True)), "not_found: Project not found"),
    ):
        with pytest.raises(ApiError, match=answer):
            routes.ticket_followups(ticket, denied)
    api.host.ready = False
    with pytest.raises(ApiError, match="forbidden"):
        routes.ticket_followups(ticket, triager)


def test_publication_requires_a_current_admin_and_keeps_settings_separate(api, routes):
    admin = replace(api, actor=ADMIN)
    [default] = routes.history(admin)
    assert default.rules == {"ui": "allow", "copy": "allow", "database": "refuse"}
    assert routes.visibility(admin).visibility == "ticket"
    assert routes.publish(dto.IntakePolicyRequest(revision=0, rules={"ui": "refuse"}), admin) == 1
    assert (
        routes.change_visibility(
            dto.IntakeVisibilityRequest(revision=0, visibility="outcome"), admin
        )
        == 1
    )
    assert routes.visibility(admin).visibility == "outcome"
    assert api.host.notices == [("ada", PROJECT, 1)]
    with pytest.raises(ApiError):
        routes.history(api)


def test_absent_authority_or_non_session_never_allocates_a_number(api, routes):
    for refused in (replace(api, host=None), replace(api, actor=replace(REQUESTER, via="key"))):
        with pytest.raises(ApiError):
            routes.submit(FORM, refused)
    with pytest.raises(ValidationError):
        dto.IntakeSubmitRequest.model_validate({**FORM.dump(), "actor": "other"})
    with pytest.raises(ValidationError):
        dto.IntakeReplyRequest(revision=True, body="Reply")
    assert routes.submit(FORM, api) == 1


def test_prompt_revisions_rollback_and_failure_handoff_are_separate_from_requester(api, routes):
    from crewhub_loops.domain.intake_advice import DEFAULT_PROMPT
    from crewhub_loops.domain.intake_lead import Prompts
    from test_intake_lead import Authority

    admin = replace(api, actor=ADMIN, host=Authority())
    with write_tx(api.app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")
    assert routes.prompts(admin).versions == []
    first = dto.IntakePromptRequest(revision=0, text=DEFAULT_PROMPT)
    assert routes.publish_prompt(first, admin) == 1
    with pytest.raises(ApiError, match="Preview"):
        routes.publish_prompt(dto.IntakePromptRequest(revision=1, text="Second"), admin)
    with write_tx(api.app.db) as tx:
        assert Prompts(tx, ADMIN, PROJECT, admin.host).publish("Second", 1) == 2
    assert (
        routes.restore_prompt(dto.IntakeRestoreRequest(revision=2, source_revision=1), admin) == 3
    )
    assert [v.text for v in routes.prompts(admin).versions] == [
        DEFAULT_PROMPT,
        "Second",
        DEFAULT_PROMPT,
    ]
    assert admin.host.notices[-1] == ("ada", PROJECT, "prompt", 3)
    with pytest.raises(ApiError):
        routes.prompts(api)
    routes.submit(FORM, api)
    [own] = routes.own(api).requests
    with write_tx(api.app.db) as tx:
        intake_store.append(
            tx, PROJECT, own.request_id, 1, "escalate", "leader", {"reason": "failure"}
        )
    worker = replace(api, actor=TRIAGER)
    [item] = routes.inbox(worker).requests
    assert item.lead_state == "lead_failed"
    assert (
        routes.clarify(
            dto.IntakeClassesRequest(scope=item.scope, classes=["copy"], reason="Heading only"),
            worker,
        )
        == 3
    )
    pending = routes.review(own.request_id, replace(api, actor=SECOND))
    assert pending.after == ["copy"]
    assert "leadState" not in routes.own(api).requests[0].dump()


def test_preview_rechecks_authority_and_versions_after_the_adapter_returns(api, routes):
    from crewhub_loops.domain import intake_advice as advice

    admin = replace(api, actor=ADMIN)
    with write_tx(api.app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")
    seen = []

    class Fake:
        def advise(self, lead, brief):
            # A second transaction can start and finish while a preview is out.
            with write_tx(api.app.db) as tx:
                assert not tx.query("SELECT 1 FROM p_intake_requests")
            seen.append((lead, brief))
            if len(seen) == 3:
                routes.publish(dto.IntakePolicyRequest(revision=0, rules={"copy": "refuse"}), admin)
            return advice.Findings((advice.Evidence("copy", "heading"),))

    call = next(
        row.endpoint for row in human_routes(preview=Fake()).routes if row.name == "preview_prompt"
    )
    body = dto.IntakePreviewRequest(revision=0, text="Draft", example="copy")
    with pytest.raises(ApiError):
        call(body, api)
    assert not seen
    one = {"result": "classes", "evidence": [{"name": "copy", "quote": "heading"}]}
    assert call(body, admin).dump() == {"draft": one, "current": one}
    assert [brief.prompt for _, brief in seen] == ["Draft", advice.DEFAULT_PROMPT]
    assert seen[0][0] == "leader" and seen[0][1].safety == advice.SAFETY
    with pytest.raises(ApiError) as changed:
        call(body, admin)
    assert changed.value.code == "version_conflict"
    assert routes.prompts(admin).versions == [] and routes.own(api).requests == []


def test_preview_never_forwards_unvalidated_remarks_or_a_real_question(api, routes):
    from crewhub_loops.domain import intake_advice as advice

    admin = replace(api, actor=ADMIN)
    with write_tx(api.app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")

    class Fake:
        def advise(self, lead, brief):
            return advice.Question("First line\nSecond line")

    call = next(
        row.endpoint for row in human_routes(preview=Fake()).routes if row.name == "preview_prompt"
    )
    body = dto.IntakePreviewRequest(revision=0, text="Draft", example="unclear")
    assert call(body, admin).draft.dump() == {"result": "invalid", "evidence": []}
    assert routes.prompts(admin).versions == [] and routes.own(api).requests == []
