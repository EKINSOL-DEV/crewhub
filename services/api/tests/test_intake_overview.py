"""CL-856: what waits for a person in Intake, the closed requests, and a kind that is written wrong."""

import json
import re
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import intake_advice, intake_service
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import InvalidDecisionError, Scope
from crewhub_loops.timeutil import utcnow
from test_intake_service import ADMIN, BOTH, PROJECT, REQUESTER, SECOND, assess, submit, use
from test_intake_service import world as world


def test_the_count_is_what_this_person_can_do_something_with(world: Any) -> None:
    jo, eli, sam = use(world), use(world, BOTH), use(world, SECOND)
    assert (jo.waiting_for_me(), sam.waiting_for_me()) == (0, 0)
    scope = assess(world, submit(world), "copy", "database")
    assert (jo.waiting_for_me(), eli.waiting_for_me(), sam.waiting_for_me()) == (1, 1, 0)
    jo.correct(scope, frozenset({"copy"}), "Only a label")
    # The proposal waits for a second person, not for the triager; who is both counts it once
    assert (jo.waiting_for_me(), eli.waiting_for_me(), sam.waiting_for_me()) == (0, 1, 1)
    sam.confirm_correction(sam.review_correction("r1").scope)
    jo.ask(jo.triage("r1").scope, "Which label?")
    assert jo.waiting_for_me() == 0  # it waits for the requester
    use(world, REQUESTER).reply_to("r1", jo.triage("r1").scope.revision, "The first")
    assert jo.waiting_for_me() == 1
    jo.decline(jo.triage("r1").scope, "Not now")
    assert (jo.waiting_for_me(), eli.waiting_for_me(), sam.waiting_for_me()) == (0, 0, 0)


def test_a_triager_finds_closed_requests_again_newest_first(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(intake_service, "CLOSED", 2)
    jo = use(world)
    for name in ("r1", "r2", "r3", "r4"):
        use(world, REQUESTER).submit(name, "Spelling", "Fix a heading")
    for name in ("r1", "r3", "r4"):
        jo.decline(jo.triage(name).scope, f"No to {name}")
    first = jo.page(closed=True)
    assert [(i.request.request_id, i.request.reason) for i in first.requests] == [
        ("r4", "No to r4"),
        ("r3", "No to r3"),
    ]
    last = jo.page(closed=True, before=first.next)
    assert [i.request.request_id for i in last.requests] == ["r1"] and last.next is None
    assert [i.request.request_id for i in jo.inbox()] == ["r2"]
    for other in (use(world, REQUESTER), use(world, SECOND)):
        with pytest.raises(ApiError):
            other.page(closed=True)


def test_the_query_of_the_inbox_leaves_out_exactly_what_the_page_left_out(world: Any) -> None:
    """Beside the reading it replaced: every request, and then a look at each."""
    tx, _ = world
    jo = use(world)
    asked = {"body": "x", "audience": "ticket"}
    after = {
        "nothing": [],
        "a reply": [("reply", {"body": "x"})],
        "a reply that was looked at": [("reply", {"body": "x"}), ("ask", asked)],
        "two replies, one looked at": [
            ("reply", {"body": "x"}),
            ("ask", asked),
            ("reply", {"body": "y"}),
        ],
        "a note for the team": [
            ("reply", {"body": "x"}),
            ("ask", {**asked, "audience": "internal"}),
        ],
    }
    names = []
    for end in (None, *store.ENDINGS):
        for rows in after.values():
            names.append(name := f"r{len(names)}")
            use(world, REQUESTER).submit(name, "Spelling", "Fix a heading")
            history: list[tuple[str, dict[str, Any]]] = [("reply", {"body": "before"})]
            if end == "accept":  # with its ticket
                jo.clarify(jo.triage(name).scope, frozenset({"copy"}), "Only a label")
                jo.accept(jo.triage(name).scope, "backlog")
                history = []
            elif end:
                history.append((end, {"reason": "No", "classes": []}))
            for kind, payload in history + rows:
                at = tx.query_one(
                    "SELECT max(revision) FROM p_intake_history WHERE stream_id=?", (name,)
                )[0]
                if kind == "ask":
                    payload = {**payload, "reply_revision": at}
                tx.execute(
                    "INSERT INTO p_intake_history VALUES (?,?,?,?,?,?,?,'2026-12-23T10:00:00.000Z')",
                    (
                        PROJECT,
                        f"{name}-{at}",
                        name,
                        at + 1,
                        kind,
                        REQUESTER.id,
                        json.dumps(payload),
                    ),
                )
    every = [jo._triage(name) for name in names]
    kept = [i for i in every if i.request.view.outcome.status == "intake" or i.waiting_moderation]
    assert jo.inbox() == tuple(kept) and 0 < len(kept) < len(every)


DAMAGE = {  # what its history holds, as (kind, payload)
    "no start": [("reply", {"body": "x"})],
    "no title": [("submit", {})],
    "a reply without a text": [("submit", {"title": "T", "body": "B"}), ("reply", {})],
}


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("ended", [False, True])
def test_one_damaged_request_hides_no_other_and_nobody_decides_on_it(
    world: Any, damage: str, ended: bool
) -> None:
    tx, _ = world
    submit(world)
    if ended:
        use(world).decline(use(world).triage("r1").scope, "No")
    tx.execute("INSERT INTO p_intake_requests VALUES (?,'r9',99)", (PROJECT,))
    rows = DAMAGE[damage] + ([("decline", {"reason": "No", "classes": []})] if ended else [])
    for n, (kind, payload) in enumerate(rows, 1):
        bound = {"request_revision": n - 1, "policy_revision": 0, "prompt_revision": 0}
        tx.execute(
            "INSERT INTO p_intake_history VALUES (?,?,'r9',?,?,?,?,'2026-12-23T10:00:00.000Z')",
            (PROJECT, f"e{n}", n, kind, REQUESTER.id, json.dumps(payload | bound)),
        )
    jo, eli, own = use(world), use(world, BOTH), use(world, REQUESTER)
    page = jo.page(closed=ended)
    assert [i.request.request_id for i in page.requests] == ["r1"]
    assert page.unreadable == ("AL-99",)
    assert "r1" in [r.request_id for r in own.own()]  # nor from its requester
    # who sees its number, when it can be known whose it is
    assert own.own_page().unreadable == (("AL-99",) if damage != "no start" else ())
    before = store.history(tx, PROJECT, "r9")
    scope = Scope(PROJECT, "r9", len(rows), 0, 0)
    for decide in (
        lambda: eli.accept(scope, "backlog"),
        lambda: jo.decline(scope, "No"),
        lambda: jo.ask(scope, "What?"),
        lambda: jo.clarify(scope, frozenset({"copy"}), "Read"),
        lambda: jo.correct(scope, frozenset({"copy"}), "Read"),
        lambda: use(world, SECOND).confirm_correction(scope),
        lambda: use(world, SECOND).refuse_correction(scope, "No"),
        lambda: own.reply(scope, "More"),
    ):
        with pytest.raises((ApiError, store.ConflictError, InvalidDecisionError)):
            decide()
    assert store.history(tx, PROJECT, "r9") == before
    assert not tx.query("SELECT 1 FROM tickets WHERE number=99")


def test_a_kind_with_a_capital_is_refused_in_words_that_say_so(world: Any) -> None:
    scope, jo = submit(world), use(world)
    said = re.escape("Write each kind in lower case, without spaces around it")
    with pytest.raises(ApiError, match=said) as refused:
        jo.clarify(scope, frozenset({"Payments"}), "Money")
    assert refused.value.detail == {"reason": "kind_name"}
    scope = assess(world, scope, "copy")
    with pytest.raises(ApiError, match=said):
        jo.correct(scope, frozenset({"copy", " ui"}), "Money")
    with pytest.raises(ApiError, match=said):
        use(world, ADMIN).publish_policy({"Payments": "allow"}, 0)


def test_a_lead_that_was_never_asked_did_not_fail(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit(world)
    late = utcnow() + intake_advice.TIMEOUT
    monkeypatch.setattr(intake_service, "utcnow", lambda: late)
    assert use(world).triage("r1").lead_state == "unanswered"
    world[1].lead = False
    assert use(world).triage("r1").lead_state == "no_lead"
    assert use(world).waiting_for_me() == 1


def test_who_publishes_reads_first_how_many_requests_lose_their_classes(world: Any) -> None:
    ada, jo = use(world, ADMIN), use(world)
    scope = submit(world)
    use(world, REQUESTER).submit("r2", "Another", "No classes yet")
    assert ada.classified() == 0
    assess(world, scope, "copy", "database")
    assert ada.classified() == 1
    jo.correct(jo.triage("r1").scope, frozenset({"copy"}), "Only a label")
    assert ada.classified() == 1  # its change goes too
    ada.publish_policy({"copy": "allow"}, 0)
    assert ada.classified() == 0 and jo.triage("r1").proposal is None
    for other in (jo, use(world, REQUESTER)):
        with pytest.raises(ApiError):
            other.classified()
