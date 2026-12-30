"""CL-856: a requester withdraws their own request, and a triager their own open proposal."""

import json
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import InvalidDecisionError
from crewhub_loops.domain.intake_lead import Lead, Run
from test_intake_lead import COPY, LEAD, Authority
from test_intake_service import (
    BOTH,
    OTHER,
    PROJECT,
    REQUESTER,
    SECOND,
    TRIAGER,
    assess,
    submit,
    use,
)
from test_intake_service import world as world


def told(world: Any) -> list[tuple[str, str]]:
    rows = world[0].query("SELECT payload FROM events WHERE type='intake.notice' ORDER BY seq")
    world[0].execute("DELETE FROM events WHERE type='intake.notice'")
    news = [json.loads(r["payload"]) for r in rows]
    assert all(n["key"] == "AL-1" and len(n) == 3 for n in news)
    return sorted((n["recipientId"], n["what"]) for n in news)


def test_who_asked_withdraws_it_and_that_ends_everything(world: Any) -> None:
    scope = assess(world, submit(world), "copy", "database")
    jo, second, own = use(world), use(world, SECOND), use(world, REQUESTER)
    jo.correct(scope, frozenset({"copy"}), "Only a label")
    seen = second.review_correction("r1").scope
    told(world)
    own.withdraw("r1")
    assert told(world) == [(p.id, "withdrawn") for p in (BOTH, TRIAGER, SECOND)]
    [mine] = own.own()
    assert mine.view.outcome.status == "withdrawn" and mine.reason is None
    assert mine.body == "Fix a heading"  # nothing is deleted
    assert [i.request.request_id for i in jo.page(closed=True).requests] == [
        "r1"
    ] and jo.inbox() == ()
    assert second.review_targets() == []
    item = jo.triage("r1")
    for late in (
        lambda: jo.accept(item.scope, "planned"),
        lambda: jo.decline(item.scope, "No"),
        lambda: own.reply(item.scope, "More"),
        lambda: own.withdraw("r1"),
    ):
        with pytest.raises(store.ConflictError):
            late()
    with pytest.raises(ApiError, match="not_found"):  # for them there is nothing left to answer
        second.confirm_correction(seen)
    assert told(world) == []


def test_a_request_of_somebody_else_answers_as_one_that_does_not_exist(world: Any) -> None:
    submit(world)
    said = []
    for person in (OTHER, TRIAGER):  # a restricted person, and one who reads it in the inbox
        for request in ("r1", "never"):
            with pytest.raises(ApiError) as refused:
                use(world, person).withdraw(request)
            said.append(
                (person.id, refused.value.code, refused.value.message, refused.value.detail)
            )
    assert said[0] == said[1] and said[2] == said[3]
    assert len(store.history(world[0], PROJECT, "r1")) == 1


def test_after_a_decision_there_is_nothing_to_withdraw(world: Any) -> None:
    scope = assess(world, submit(world), "copy")
    use(world).accept(scope, "planned")
    with pytest.raises(store.ConflictError):
        use(world, REQUESTER).withdraw("r1")


def test_a_late_answer_of_the_lead_changes_nothing(world: Any) -> None:
    tx, _ = world
    tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")
    host = Authority()
    host.bound = Run(submit(world), "leader")
    use(world, REQUESTER).withdraw("r1")
    before = store.history(tx, PROJECT, "r1")
    lead = Lead(tx, LEAD, host.bound, host)
    for late in (lambda: lead.record(COPY), lead.failed):
        with pytest.raises(store.ConflictError):
            late()
    assert store.history(tx, PROJECT, "r1") == before


def test_only_the_proposer_takes_an_open_proposal_back_and_it_loosens_nothing(world: Any) -> None:
    scope = assess(world, submit(world), "copy", "database")
    jo, second, eli = use(world), use(world, SECOND), use(world, BOTH)
    jo.correct(scope, frozenset({"copy", "billing"}), "Not the database")
    seen = second.review_correction("r1").scope
    told(world)
    with pytest.raises(InvalidDecisionError):
        eli.retract_correction(seen)  # a triager too, and not the proposer
    jo.retract_correction(seen)
    assert told(world) == [(BOTH.id, "correction_retracted"), (SECOND.id, "correction_retracted")]
    item = jo.triage("r1")
    assert (item.lead_state, item.proposal, item.classes) == ("review", None, {"copy", "database"})
    # The yes of the second person came a moment later: their page says the proposal is gone
    with pytest.raises(ApiError, match="not_found"):
        second.confirm_correction(seen)
    with pytest.raises(InvalidDecisionError):
        jo.retract_correction(item.scope)
    # Dropping the kind again still needs the second person
    jo.correct(item.scope, frozenset({"copy"}), "Only a label")
    assert jo.triage("r1").proposal and second.review_targets() == ["r1"]
    # And the other way round: who confirms first wins
    second.confirm_correction(second.review_correction("r1").scope)
    with pytest.raises(store.ConflictError):
        jo.retract_correction(jo.triage("r1").scope.__class__(PROJECT, "r1", 5, 0, 0))
