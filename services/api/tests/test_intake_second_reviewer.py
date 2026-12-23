"""CL-856: the second person at a sensitive class reads the one request they decide on, while the
proposal is open, and says yes or no to exactly what they read."""

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_files import add
from crewhub_loops.domain.intake_history import InvalidDecisionError, Scope
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.uploads.service import AttachmentRow
from test_intake_service import ADMIN, BOTH, PROJECT, REQUESTER, SECOND, TRIAGER, assess, use
from test_intake_service import world as world
from test_plugin_intake_host import change_roles

REASON = "The screenshot shows a table of payments"


def send_file(who: Intake, name: str, action: str = "intake.note") -> str:
    row = AttachmentRow(
        name, None, who.actor.id, f"{name}.png", "image/png", 4, None, None, name, intake=True
    )
    if who.actor == REQUESTER:
        action = "intake.submit"
    add(who.tx, PROJECT, who.actor.id, action, row, "")
    return name


@pytest.fixture
def proposal(world: Any) -> Scope:
    """Kim's request, found to touch the database. Jo proposes to call it copy."""
    kim, jo = use(world, REQUESTER), use(world)
    kim.submit("r1", "Totals", "Show them", [send_file(kim, "own")])
    kim.submit("r2", "Another", "Hidden", [send_file(kim, "other")])
    jo.ask(jo.triage("r1").scope, "Which week?", [send_file(jo, "question")])
    kim.reply(jo.triage("r1").scope, "This one", [send_file(kim, "answer")])
    scope = assess(world, jo.triage("r1").scope, "database")
    jo.correct(scope, frozenset({"copy"}), "Only a label")
    jo.ask(jo.triage("r1").scope, "Private words", [send_file(jo, "note")], internal=True)
    return jo.triage("r1").scope


def refusal(call: Callable[[], object]) -> tuple[str, str]:
    with pytest.raises(ApiError) as answer:
        call()
    return answer.value.code, answer.value.message


def roads(who: Intake, scope: Scope) -> set[tuple[str, str]]:
    """What this person hears on every road of the second person."""
    return {
        refusal(lambda: who.review_correction(scope.request_id)),
        refusal(lambda: who.confirm_correction(scope)),
        refusal(lambda: who.refuse_correction(scope, REASON)),
        refusal(lambda: who.file(scope.request_id, "own")),
    }


def readable(who: Intake) -> list[str]:
    found = []
    for name in ("own", "question", "answer", "note", "other"):
        try:
            who.file("r2" if name == "other" else "r1", name)
        except ApiError:
            continue
        found.append(name)
    return found


def test_they_read_that_one_request_and_only_hear_that_there_are_notes(
    world: Any, proposal: Scope
) -> None:
    sam = use(world, SECOND)
    shown = sam.review_correction("r1")
    assert (shown.scope, shown.key, shown.title, shown.body) == (
        proposal,
        "AL-1",
        "Totals",
        "Show them",
    )
    assert [(m.revision, m.body) for m in shown.messages] == [(1, "Which week?"), (2, "This one")]
    assert shown.has_notes and "Private words" not in repr(shown)
    assert shown.reason == "Only a label"
    assert readable(sam) == ["own", "question", "answer"]
    assert refusal(sam.inbox)[0] == "forbidden"


def test_without_an_open_proposal_of_somebody_else_there_is_no_request(
    world: Any, proposal: Scope
) -> None:
    tx, sam = world[0], use(world, SECOND)
    [none] = roads(sam, replace(proposal, request_id="r-none"))
    assert none[0] == "not_found"
    assert roads(sam, replace(proposal, request_id="r2")) == {none}  # no proposal there
    with tx.savepoint():
        change_roles(tx, TRIAGER.id, "triager", "sensitive_reviewer")
        jo = use(world)
        for call in (
            lambda: jo.review_correction("r1"),
            lambda: jo.confirm_correction(proposal),
            lambda: jo.refuse_correction(proposal, REASON),
        ):
            assert refusal(call) == none  # their own proposal
    sam.refuse_correction(proposal, REASON)
    assert roads(sam, proposal) == {none}  # answered
    assert readable(sam) == []
    use(world).decline(use(world).triage("r1").scope, "Not now")
    assert roads(sam, proposal) == {none}  # decided
    tx.execute("UPDATE project_plugins SET enabled=0 WHERE project_id=?", (PROJECT,))
    for call in (sam.review_correction, lambda r: sam.file(r, "own")):
        with pytest.raises(store.UnavailableError):  # `Endpoint` gives it the same answer
            call("r1")


def test_a_requester_is_never_the_second_person_of_their_own_request(world: Any) -> None:
    change_roles(world[0], SECOND.id, "intake", "sensitive_reviewer")
    sam, jo = use(world, SECOND), use(world)
    sam.submit("r1", "Totals", "Show them", [send_file(sam, "own", "intake.submit")])
    jo.correct(assess(world, jo.triage("r1").scope, "database"), frozenset({"copy"}), "A label")
    scope = jo.triage("r1").scope
    none = refusal(lambda: sam.review_correction("r-none"))
    for call in (
        lambda: sam.review_correction("r1"),
        lambda: sam.confirm_correction(scope),
        lambda: sam.refuse_correction(scope, REASON),
    ):
        assert refusal(call) == none
    assert sam.review_targets() == []
    change_roles(world[0], SECOND.id, "sensitive_reviewer")
    assert refusal(lambda: sam.file("r1", "own")) == none  # nor their file along this road
    use(world, BOTH).confirm_correction(scope)  # somebody else can


def test_who_does_not_hold_the_role_now_never_comes_here(world: Any, proposal: Scope) -> None:
    sam = use(world, SECOND)
    change_roles(world[0], SECOND.id)
    gone = roads(sam, proposal)
    assert gone == roads(sam, replace(proposal, request_id="r-none"))
    assert {code for code, _ in gone} == {"forbidden"}
    with pytest.raises(sqlite3.IntegrityError, match="restricted"):  # they cannot hold it at all
        change_roles(world[0], REQUESTER.id, "intake", "sensitive_reviewer")
    change_roles(world[0], SECOND.id, "sensitive_reviewer")
    assert use(world, SECOND).review_correction("r1")
    for who in (
        REQUESTER,
        replace(SECOND, restricted=True),
        replace(SECOND, kind="agent", via="key"),
    ):
        for call in (Intake.review_correction, lambda s, r: s.refuse_correction(proposal, REASON)):
            assert refusal(lambda c=call, w=who: c(use(world, w), "r1"))[0] == "forbidden"


def test_a_yes_or_a_no_is_bound_to_what_they_read(world: Any, proposal: Scope) -> None:
    sam, jo = use(world, SECOND), use(world)
    jo.ask(proposal, "Another note", internal=True)  # the proposal is still open, one step on
    for call in (
        lambda: sam.confirm_correction(proposal),
        lambda: sam.refuse_correction(proposal, REASON),
    ):
        with pytest.raises(store.ConflictError):
            call()
    read = sam.review_correction("r1").scope
    use(world, REQUESTER).reply(read, "It is about payments")  # a reply ends the proposal
    assert {c for c, _ in roads(sam, read)} == {"not_found"}
    assert sam.review_targets() == []
    again = assess(world, jo.triage("r1").scope, "database")
    jo.correct(again, frozenset({"ui"}), "A colour")
    with pytest.raises(store.ConflictError):
        sam.confirm_correction(read)
    shown = sam.review_correction("r1")
    assert shown.messages[-1].body == "It is about payments" and shown.after == {"ui"}
    kinds = [e.kind for e in store.history(world[0], PROJECT, "r1")]
    assert "confirm_correction" not in kinds and "sensitive_review" not in kinds


def test_a_no_keeps_the_classes_and_shows_as_a_yes_does(world: Any, proposal: Scope) -> None:
    sam, jo = use(world, SECOND), use(world)
    with pytest.raises(ValueError):
        sam.refuse_correction(proposal, " ")
    sam.refuse_correction(proposal, REASON)
    item = jo.triage("r1")
    assert item.lead_state == "review" and item.classes == {"database"} and item.pending is None
    assert item.answer is not None
    assert (item.answer.confirmed, item.answer.author, item.answer.reason) == (
        False,
        SECOND.id.title(),
        REASON,
    )
    assert REASON not in repr(use(world, REQUESTER).requester("r1"))
    with pytest.raises(InvalidDecisionError, match="refuse"):
        use(world, BOTH).accept(item.scope, "planned")
    jo.correct(item.scope, frozenset({"copy"}), "Now with the screenshot explained")
    assert jo.triage("r1").answer is None
    sam.confirm_correction(sam.review_correction("r1").scope)
    item = jo.triage("r1")
    assert item.classes == {"copy"} and item.answer is not None
    assert (item.answer.confirmed, item.answer.reason) == (True, None)


def test_a_no_to_named_classes_leaves_the_request_as_it_was(world: Any) -> None:
    """The lead could not tell. A person's own naming of the classes waits for a second one too."""
    use(world, REQUESTER).submit("r1", "Totals", "Show them")
    jo, sam = use(world), use(world, SECOND)
    scope = jo.triage("r1").scope
    store.append(world[0], PROJECT, "r1", 1, "escalate", "leader", {"reason": "failure"})
    jo.clarify(replace(scope, revision=2), frozenset({"copy"}), "Only a label")
    sam.refuse_correction(sam.review_correction("r1").scope, REASON)
    item = jo.triage("r1")
    assert item.classes == {"unclassified"}
    with pytest.raises(InvalidDecisionError, match="clarify"):
        use(world, BOTH).accept(item.scope, "planned")
    jo.correct(item.scope, frozenset({"copy"}), "Looked again")
    assert sam.review_targets() == ["r1"]


def test_a_requester_never_names_or_changes_the_classes_of_their_own_request(world: Any) -> None:
    """Else "needs a person" would start from what they call it themselves. An admin neither."""
    tx = world[0]
    change_roles(tx, BOTH.id, "intake", "triager", "sensitive_reviewer")
    change_roles(tx, ADMIN.id, "intake", "triager", "sensitive_reviewer")
    use(world, ADMIN).publish_policy({"copy": "allow", "ui": "allow"}, 0)
    for who in (BOTH, ADMIN):
        me, rid = use(world, who), who.id
        me.submit(rid, "Totals", "Show them")
        assert me.triage(rid).own and not use(world).triage(rid).own
        for name, to in (("clarify", "copy"), ("correct", "ui")):
            scope = me.triage(rid).scope
            with pytest.raises(InvalidDecisionError, match="Somebody else than the requester"):
                getattr(me, name)(scope, frozenset({to}), "One word")
            assert me.triage(rid).scope == scope  # nothing written
            if name == "clarify":  # another triager names them, and then they stay the other's
                use(world).clarify(scope, frozenset({"copy"}), "One word")
        # Adding information and ending it stay possible
        me.reply(me.triage(rid).scope, "Also the footer")
        me.decline(me.triage(rid).scope, "Not needed any more")
    assert not tx.query("SELECT id FROM tickets")


def test_a_requester_never_accepts_their_own_request_that_needs_a_person(world: Any) -> None:
    tx, _ = world
    change_roles(tx, BOTH.id, "intake", "triager", "sensitive_reviewer")
    use(world, ADMIN).publish_policy({"copy": "allow", "database": "needs_human"}, 0)
    eli, jo = use(world, BOTH), use(world)
    eli.submit("r1", "Totals", "Show them")
    jo.clarify(jo.triage("r1").scope, frozenset({"copy", "database"}), "It reads a table")
    shown = eli.triage("r1")
    assert (shown.needs_sensitive, shown.needs_other) == (("database",), True)
    with pytest.raises(InvalidDecisionError, match="did not ask for it"):
        eli.accept(shown.scope, "planned")
    assert not tx.query("SELECT id FROM tickets")
    change_roles(tx, SECOND.id, "triager", "sensitive_reviewer")
    morgan = use(world, SECOND)
    assert not morgan.triage("r1").needs_other
    assert morgan.accept(shown.scope, "planned") == "AL-1"
    # An ordinary class that somebody else named: they may accept it themselves
    eli.submit("r2", "Spelling", "One word")
    jo.clarify(jo.triage("r2").scope, frozenset({"copy"}), "One word")
    assert not eli.triage("r2").needs_other
    assert eli.accept(eli.triage("r2").scope, "backlog") == "AL-2"


def test_a_requester_never_approves_their_own_follow_up(world: Any) -> None:
    """Else words that nobody else read stand on the ticket as reviewed."""
    tx = world[0]
    change_roles(tx, BOTH.id, "intake", "triager")
    use(world, ADMIN).publish_policy({"copy": "allow"}, 0)
    eli, jo = use(world, BOTH), use(world)
    eli.submit("r1", "Spelling", "One word")
    jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "One word")
    jo.accept(jo.triage("r1").scope, "backlog")
    reply = eli.reply(eli.triage("r1").scope, "Also drop the old table")
    scope = eli.triage("r1").scope
    with pytest.raises(InvalidDecisionError, match="Somebody else than the requester"):
        eli.moderate(scope, reply)
    assert eli.triage("r1").waiting_moderation == (reply,)
    jo.moderate(scope, reply)
