"""One restricted advisory run. All examples and lead responses are local in-memory data."""

from dataclasses import replace
from datetime import timedelta

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import (
    intake_advice as advice,
)
from crewhub_loops.domain import (
    intake_lead,
    intake_service,
)
from crewhub_loops.domain import (
    intake_store as store,
)
from crewhub_loops.domain.intake_history import InvalidDecisionError, Scope
from crewhub_loops.domain.intake_lead import Lead, Prompts, Run
from crewhub_loops.timeutil import parse_iso
from test_intake_service import ADMIN, BOTH, PROJECT, REQUESTER, SECOND, TRIAGER, Host, submit, use
from test_intake_service import world as world

LEAD = Principal("leader", "agent", "Lead", "key", agent_role="lead")
COPY = advice.Findings((advice.Evidence("copy", "heading"),))


class Authority(Host):
    def __init__(self):
        super().__init__()
        self.bound = None

    def current_run(self, tx, project, request_id):
        return self.bound

    def notify(self, tx, owner, project, revision, *, setting="policy"):
        if self.fail_notice:
            raise RuntimeError("Unavailable queue")
        self.notices.append((owner, project, setting, revision))


@pytest.fixture
def job(world):
    tx, _ = world
    tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")
    host = Authority()
    host.bound = Run(submit(world), "leader")
    return Lead(tx, LEAD, host.bound, host)


def test_limited_input_contains_only_request_data_and_the_bound_assessment(world, job):
    brief = job.input()
    assert brief.data == advice.RequestText("Spelling", "Fix a heading")
    assert brief.safety == advice.SAFETY
    assert brief.classes == ("copy", "database", "ui")
    assert (
        job.record(
            advice.Findings((advice.Evidence("ui", "Fix"), advice.Evidence("copy", "heading")))
        )
        == 2
    )
    saved = store.history(job.tx, PROJECT, "r1")[-1]
    assert saved.payload["classes"] == ["copy", "ui"]
    assert saved.payload["evidence"] == {"copy": "heading", "ui": "Fix"}
    with pytest.raises(store.ConflictError):
        job.record(COPY)
    item = use(world).triage("r1")
    assert item.lead_state == "review"
    assert item.classes == {"copy", "ui"}
    assert not job.tx.query("SELECT 1 FROM tickets")
    assert use(world).accept(item.scope, "planned") == "AL-1"
    with pytest.raises(store.ConflictError):
        replace_lead(job, use(world).triage("r1").scope).input()


def replace_lead(job, scope):
    job.host.bound = Run(scope, job.actor.id)
    return replace(job, run=job.host.bound)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        advice.Findings(()),
        advice.Findings((advice.Evidence("unknown", "heading"),)),
        advice.Findings((advice.Evidence("copy", "not present"),)),
        advice.Findings((advice.Evidence("ui", "  "),)),
        advice.Findings((advice.Evidence("ui", "Fix"), advice.Evidence("ui", "heading"))),
        advice.Findings((advice.Evidence("ui", "Fix"), advice.Evidence("database", "absent"))),
        {"action": "accept", "destination": "planned"},
    ],
)
def test_one_bad_class_blocks_the_whole_answer_until_humans_clarify(world, job, bad):
    assert job.record(bad) == 2
    worker = use(world)
    item = worker.triage("r1")
    assert item.lead_state == "clarify" and not item.classes
    assert store.history(job.tx, PROJECT, "r1")[-1].kind == "escalate"
    with pytest.raises(InvalidDecisionError):
        use(world, BOTH).accept(item.scope, "backlog")
    with pytest.raises(ApiError):
        use(world, REQUESTER).clarify(item.scope, frozenset({"ui"}), "My suggestion")
    worker.clarify(item.scope, frozenset({"copy"}), "Only text changes")
    pending = worker.triage("r1")
    with pytest.raises(InvalidDecisionError):
        worker.accept(pending.scope, "backlog")
    use(world, SECOND).confirm_correction(pending.scope)
    assert worker.accept(worker.triage("r1").scope, "backlog") == "AL-1"


def test_restricted_identity_and_lead_grant_are_checked_again_after_delivery(world, job):
    assert job.input()
    for principal in (
        ADMIN,
        replace(LEAD, id="other"),
        replace(LEAD, key_scope="admin"),
        replace(LEAD, builder_reader=True),
        replace(LEAD, agent_role="worker"),
    ):
        with pytest.raises(ApiError):
            replace(job, actor=principal).record(COPY)
    with pytest.raises(ApiError):
        replace(job, run=replace(job.run)).record(COPY)
    with pytest.raises(ApiError):
        replace(job, run=replace(job.run, scope=replace(job.run.scope, request_id="r2"))).input()
    job.host.ready = False
    with pytest.raises(ApiError):
        job.input()
    job.host.ready = True
    job.tx.execute("UPDATE agents SET disabled=1 WHERE principal_id='leader'")
    with pytest.raises(ApiError):
        job.record(COPY)
    assert len(store.history(job.tx, PROJECT, "r1")) == 1


def test_separate_prompt_versions_notify_and_rollback_without_reviving_old_runs(world, job):
    prompts = Prompts(job.tx, ADMIN, PROJECT, job.host)
    with pytest.raises(ApiError):
        Prompts(job.tx, TRIAGER, PROJECT, job.host).publish("Change", 0)
    assert prompts.publish("First", 0) == 1
    assert prompts.publish("Second", 1) == 2
    with pytest.raises(store.ConflictError):
        prompts.rollback(1, 1)
    assert prompts.rollback(1, 2) == 3
    assert [(p.revision, p.text) for p in prompts.history()] == [
        (1, "First"),
        (2, "Second"),
        (3, "First"),
    ]
    assert job.host.notices == [("ada", PROJECT, "prompt", i) for i in (1, 2, 3)]
    with pytest.raises(store.ConflictError):
        job.record(COPY)
    job.host.fail_notice = True
    with pytest.raises(RuntimeError):
        prompts.publish("Never persisted", 3)
    assert len(prompts.history()) == 3
    updated = replace_lead(job, replace(job.run.scope, prompt_revision=3))
    assert updated.input().prompt == "First"
    assert updated.input().safety == advice.SAFETY


def test_preview_is_synthetic_and_uses_the_current_lead_without_a_real_run(world, job):
    seen = []

    class Local:
        def advise(self, lead, brief):
            seen.append((lead, brief))
            return advice.Findings((advice.Evidence("database", "column"),))

    job.host.bound = None
    prompts = Prompts(job.tx, ADMIN, PROJECT, job.host)
    plan = prompts.plan_preview("Draft only", "database", 0)
    assert advice.classify(Local().advise(plan.lead_id, plan.brief), plan.brief) == {
        "database": "column"
    }
    [(lead, brief)] = seen
    assert lead == "leader" and brief.prompt == "Draft only"
    assert brief.data.body == "Change a database column" and brief.safety == advice.SAFETY
    assert "Spelling" not in repr(brief) and not hasattr(brief, "tx")
    with pytest.raises(ValueError):
        prompts.plan_preview("Never sent", "r1", 0)
    assert len(seen) == 1 and not prompts.history() and not job.host.notices
    assert len(store.history(job.tx, PROJECT, "r1")) == 1
    assert not job.tx.query("SELECT 1 FROM tickets")


def test_only_the_current_published_vocabulary_and_literal_reply_evidence_count(world, job):
    assert job.record(advice.Question("Which setting?")) == 2
    assert use(world).triage("r1").lead_state == "asked"
    requester = use(world, REQUESTER)
    assert requester.requester("r1").messages[0].body == "Which setting?"
    requester.reply_to("r1", 2, "Billing labels")
    current = replace_lead(job, Scope(PROJECT, "r1", 3, 0, 0))
    assert current.input().data.replies == ("Billing labels",)
    use(world, ADMIN).publish_policy({"billing": "needs_human"}, 0)
    with pytest.raises(store.ConflictError):
        current.record(COPY)
    updated = replace_lead(job, Scope(PROJECT, "r1", 3, 1, 0))
    assert updated.input().classes == ("billing",)
    assert updated.record(advice.Findings((advice.Evidence("billing", "Billing"),))) == 4
    request = use(world).triage("r1")
    with pytest.raises(ApiError):
        use(world).accept(request.scope, "backlog")
    use(world, BOTH).accept(request.scope, "backlog")
    requester.reply_to("r1", 5, "Another question")
    with pytest.raises(store.ConflictError):
        replace_lead(job, Scope(PROJECT, "r1", 6, 1, 0)).input()
    assert use(world).triage("r1").waiting_moderation == (6,)


@pytest.mark.parametrize("reason", ["timeout", "failure", "escalation"])
def test_failed_lead_hands_off_immediately_or_on_the_exact_deadline(
    world, job, monkeypatch, reason
):
    worker = use(world)
    if reason == "timeout":
        sent = parse_iso(store.history(job.tx, PROJECT, "r1")[0].created_at)
        instant = sent + timedelta(minutes=30) - timedelta(milliseconds=1)
        monkeypatch.setattr(intake_service, "utcnow", lambda: instant)
        monkeypatch.setattr(intake_lead, "utcnow", lambda: instant)
        assert worker.triage("r1").lead_state == "waiting"
        assert job.input()
        instant += timedelta(milliseconds=1)
        with pytest.raises(store.ConflictError):
            job.record(COPY)
    elif reason == "failure":
        job.failed()
    else:
        job.record(advice.Escalation())
    (item,) = worker.inbox()
    assert (
        item.lead_state
        == {
            "timeout": "unanswered",
            "failure": "lead_failed",
            "escalation": "escalated",
        }[reason]
    )
    with pytest.raises(InvalidDecisionError):
        worker.accept(item.scope, "backlog")
    assert (
        worker.clarify(item.scope, frozenset({"copy"}), "Verified with requester")
        == item.scope.revision + 1
    )


def test_requester_cannot_clear_a_failed_class_by_adding_a_reply(world, job):
    job.record(advice.Findings((advice.Evidence("missing", "Spelling"),)))
    use(world, REQUESTER).reply_to("r1", 2, "Just copy")
    item = use(world).triage("r1")
    assert item.lead_state == "clarify"
    with pytest.raises(store.ConflictError):
        replace_lead(job, item.scope).record(COPY)


def test_new_prompt_reopens_a_completed_assessment_for_a_fresh_restricted_run(world, job):
    job.record(COPY)
    worker = use(world)
    reviewed = worker.triage("r1")
    assert reviewed.evidence == COPY.evidence
    assert not hasattr(use(world, REQUESTER).requester("r1"), "evidence")
    Prompts(job.tx, ADMIN, PROJECT, job.host).publish("New instructions", 0)
    stale = worker.triage("r1")
    assert stale.lead_state == "waiting" and not stale.classes and not stale.evidence
    with pytest.raises(InvalidDecisionError):
        worker.accept(stale.scope, "planned")
    fresh = replace_lead(job, stale.scope)
    assert fresh.input().prompt == "New instructions"
    fresh.record(COPY)
    assert worker.accept(worker.triage("r1").scope, "backlog") == "AL-1"


def test_private_notes_preserve_evidence_without_allowing_a_stale_decision(world, job):
    job.record(COPY)
    worker = use(world)
    old = worker.triage("r1").scope
    worker.ask(old, "Private note", internal=True)
    item = worker.triage("r1")
    assert item.lead_state == "review" and item.classes == {"copy"}
    assert item.evidence == COPY.evidence
    with pytest.raises(store.ConflictError):
        worker.accept(old, "planned")
    assert worker.accept(item.scope, "planned") == "AL-1"


def test_note_during_sensitive_review_keeps_the_same_pending_correction(world, job):
    job.record(advice.Findings((advice.Evidence("database", "heading"),)))
    worker = use(world)
    worker.correct(worker.triage("r1").scope, frozenset({"copy"}), "Only labels change")
    previous = worker.triage("r1").scope
    worker.ask(previous, "Check the label", internal=True)
    item = worker.triage("r1")
    assert item.classes == {"database"} and item.pending == {"copy"}
    with pytest.raises(InvalidDecisionError):
        worker.accept(item.scope, "backlog")
    with pytest.raises(store.ConflictError):
        use(world, SECOND).confirm_correction(previous)
    use(world, SECOND).confirm_correction(item.scope)
    assert worker.accept(worker.triage("r1").scope, "backlog") == "AL-1"


def test_lost_reviewer_grant_demands_new_clarification_and_confirmation(world, job):
    job.record(advice.Findings((advice.Evidence("database", "heading"),)))
    worker = use(world)
    use(world, BOTH).correct(worker.triage("r1").scope, frozenset({"ui"}), "Only labels")
    job.tx.execute("UPDATE users SET disabled=1 WHERE principal_id='eli'")
    item = worker.triage("r1")
    assert item.lead_state == "clarify" and not item.classes
    with pytest.raises(ApiError, match="not_found"):
        use(world, SECOND).confirm_correction(item.scope)
    worker.clarify(item.scope, frozenset({"copy"}), "Reviewed from scratch")
    pending = worker.triage("r1")
    with pytest.raises(InvalidDecisionError):
        worker.accept(pending.scope, "backlog")
    use(world, SECOND).confirm_correction(pending.scope)
    assert worker.accept(worker.triage("r1").scope, "backlog") == "AL-1"


def test_with_a_lead_at_work_nobody_hears_the_same_news_twice(world, job):
    def told():
        rows = job.tx.query(
            "SELECT json_extract(payload,'$.recipientId') AS who,"
            " json_extract(payload,'$.what') AS what FROM events"
            " WHERE type='intake.notice' ORDER BY seq"
        )
        news = [(r["who"], r["what"]) for r in rows]
        job.tx.execute("DELETE FROM events WHERE type='intake.notice'")
        return news

    use(world, ADMIN).publish_policy({"copy": "allow", "billing": "needs_human"}, 0)
    billing = advice.Findings((advice.Evidence("billing", "heading"),))
    lead = replace_lead(job, use(world).triage("r1").scope)
    told()
    lead.record(billing)
    assert told() == [(BOTH.id, "person_needed")]
    for n in range(3):
        use(world, REQUESTER).reply(use(world).triage("r1").scope, "More")
        # The lead read it, and no person did: it stays marked, and is told once
        lead = replace_lead(job, use(world).triage("r1").scope)
        lead.record(billing if n else COPY)
        assert use(world).triage("r1").answered
        assert told() == ([] if n else [(BOTH.id, "answered"), (TRIAGER.id, "answered")])
    second = use(world, SECOND)
    use(world).correct(use(world).triage("r1").scope, frozenset({"copy"}), "Only a label")
    assert not use(world).triage("r1").answered
    second.confirm_correction(second.review_correction("r1").scope)
    use(world, REQUESTER).reply(use(world).triage("r1").scope, "It is about money after all")
    told()
    replace_lead(job, use(world).triage("r1").scope).record(billing)
    assert told() == [(BOTH.id, "person_needed")]  # it was gone, so this is news


def test_a_class_that_became_sensitive_is_news_when_the_lead_names_it_again(world, job):
    replace_lead(job, use(world).triage("r1").scope).record(COPY)
    use(world, ADMIN).publish_policy({"copy": "needs_human"}, 0)
    for heard in (["person_needed"], []):
        job.tx.execute("DELETE FROM events WHERE type='intake.notice'")
        replace_lead(job, use(world).triage("r1").scope).record(COPY)
        rows = job.tx.query(
            "SELECT json_extract(payload,'$.what') AS what FROM events"
            " WHERE type='intake.notice' AND json_extract(payload,'$.recipientId')=?",
            (BOTH.id,),
        )
        assert [r["what"] for r in rows if r["what"] == "person_needed"] == heard
        use(world, REQUESTER).reply(use(world).triage("r1").scope, "More")
