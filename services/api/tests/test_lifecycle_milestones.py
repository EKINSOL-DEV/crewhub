"""CL-862, Milestones: the package decides as the server does, an answer the facts do not support changes nothing, and
a missing package stops new milestone work only, after the checks of rights. In memory."""

from itertools import product
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import (
    features,
    lifecycle,
    milestone_handoff,
    milestone_members,
    milestones,
    tickets,
)
from crewhub_loops.hooks.nudge_views import MilestoneFacts
from lifecycle_world import asker, check_failure_is_local, decide_with, start_without


@pytest.fixture(scope="module")
def package():
    asked = asker("milestones")

    def ask(reader, project_id, facts):
        answer = asked(MilestoneFacts(**facts))
        return answer.action, answer.refusal

    return ask


@pytest.fixture
def world(project_db):
    """Milestones on, and two ways to say who decides."""
    db = project_db
    features.set_feature(db, None, "alpha", "milestones", True, revision=0, actor_id="ada")
    made = []

    def use(ask, *, decides=True):
        lifecycle.use(
            db,
            {
                "milestones": lifecycle.Decider(
                    "milestones", ask and (lambda *q: lambda: ask(*q)), decides=decides
                )
            },
        )

    def new(title="Delivery"):
        made.append(milestones.create_milestone(db, None, "alpha", actor_id="ada", title=title))
        return made[-1]

    def change(ms, **changes):
        return milestones.patch_milestone(
            db, None, ms["id"], actor_id="ada", revision=ms["revision"], changes=changes
        )

    def hand_off(ms, *held, request="first-batch"):
        return milestone_handoff.hand_off(
            db,
            None,
            ms["id"],
            actor_id="ada",
            revision=ms["revision"],
            tickets=[(t["id"], t["version"]) for t in held],
            request_id=request,
        )

    def prepared(ms):
        return milestone_members.create_held_ticket(
            db, None, ms["id"], actor_id="ada", title="Prepared"
        )

    yield SimpleNamespace(
        db=db, use=use, new=new, change=change, hand_off=hand_off, prepared=prepared
    )
    lifecycle.use(db, {})


def test_a_failed_package_stops_new_milestone_work_of_this_server_only():
    check_failure_is_local("milestones")


def test_a_missing_package_is_the_reason_beside_a_switch_that_is_on(project_db, monkeypatch):
    features.set_feature(project_db, None, "alpha", "milestones", True, revision=0, actor_id="ada")
    _, rows = start_without("milestones", project_db, monkeypatch)
    row = next(r for r in rows if r.id == "milestones")
    assert (row.value, row.reason) == (True, "package_unavailable")


def test_the_package_gives_the_answer_of_the_server_on_every_question(package):
    states = ("planned", "active", "done", "cancelled")
    for current, wanted, edits in product(states, (None, *states), (False, True)):
        own = milestones.change_choices(current, wanted, edits=edits)
        facts = {"operation": "change", "current": current, "wanted": wanted, "edits": edits}
        first = next(iter(own.refusals), None)
        assert package(None, "p", facts) == (None if first else own.action, first), facts
    yes_no = (False, True)
    for status, archived, other, waiting, carrier in product(
        ("backlog", "planned", "in_progress", "review", "done"), yes_no, yes_no, yes_no, yes_no
    ):
        row = {
            "archived_at": "now" if archived else None,
            "status": status,
            "assignee_id": "else" if other else None,
            "waiting_on_id": "ada" if waiting else None,
            "is_carrier": carrier,
        }
        facts = {
            "operation": "handoff",
            "current": "active",
            "archived": archived,
            "ticket_status": status,
            "assigned_elsewhere": other,
            "waiting": waiting,
            "carrier": carrier,
        }
        first = milestone_handoff.exclusion(row, "leader")  # type: ignore[arg-type]
        assert package(None, "p", facts) == (None if first else "handoff", first), facts


def test_with_the_package_deciding_a_milestone_runs_as_before(world):
    asked = []
    judge = decide_with(world.db, "milestones")  # as the server installs it
    ask = judge._ask
    judge._ask = lambda *question: asked.append(question[2]) or ask(*question)
    ms = world.change(world.new(), state="active")
    held, moved = world.prepared(ms), world.prepared(ms)
    tickets.update_ticket(
        world.db, None, moved["id"], actor_id="ada", version=moved["version"],
        changes={"waiting_on_id": "ada"},
    )  # fmt: skip
    moved = tickets.get_ticket(world.db, moved["id"])
    with pytest.raises(ApiError, match="snapshot_stale") as stale:
        world.hand_off(ms, held, moved)
    assert stale.value.detail["reasons"] == {moved["id"]: "waiting"}
    result, made = world.hand_off(ms, held)
    assert made and result["count"] == 1
    assert [f["operation"] for f in asked] == ["change", "handoff", "handoff", "handoff"]
    closed = world.change(milestones.get_milestone(world.db, ms["id"]), state="done")
    with pytest.raises(ApiError, match="milestone_closed"):
        world.change(closed, title="Later")
    with pytest.raises(ApiError, match="validation_error"):
        world.change(closed, state="planned")


@pytest.mark.parametrize("answer", [("done", None), (None, "waiting"), (None, None), "broken"])
def test_an_answer_the_facts_do_not_support_changes_nothing(world, answer):
    ms = world.new()
    held = world.prepared(ms)

    def ask(*_):
        if answer == "broken":
            raise RuntimeError("private text")
        return answer

    world.use(ask)
    for write in (lambda: world.change(ms, state="active"), lambda: world.hand_off(ms, held)):
        with pytest.raises(ApiError) as refused:
            write()
        assert refused.value.status == 503 and "private" not in refused.value.message
    assert milestones.get_milestone(world.db, ms["id"]) == ms
    assert tickets.get_ticket(world.db, held["id"]) == held
    assert world.change(ms, state="cancelled")["state"] == "cancelled"  # a way back stays open
    world.use(ask, decides=False)  # compared only: the server decides
    assert world.change(world.new(), state="active")["state"] == "active"


def test_without_the_package_rights_come_first_and_every_way_back_works(world):
    ms = world.change(world.new(), state="active")
    held, loose = world.prepared(ms), tickets.create_ticket(
        world.db, None, actor_id="ada", project="alpha", title="Loose"
    )  # fmt: skip
    first, _ = world.hand_off(ms, held)
    with world.db.write() as conn:  # an agent with no place in this project
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('helper', 'agent', 'helper', 'now')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('helper', 'h', 'lead')"
        )
    ms = milestones.get_milestone(world.db, ms["id"])
    world.use(None)

    def writes(actor, ref):
        who = {"actor_id": actor}
        seen = {**who, "revision": ms["revision"]}
        db = world.db
        return {
            "create": lambda: milestones.create_milestone(
                db, None, "alpha" if ref == ms["id"] else "unknown", title="New", **who
            ),
            "patch": lambda: milestones.patch_milestone(
                db, None, ref, changes={"title": "New"}, **seen
            ),
            "held": lambda: milestone_members.create_held_ticket(db, None, ref, title="New", **who),
            "attach": lambda: milestone_members.attach_tickets(
                db, None, ref, tickets=[(loose["id"], loose["version"])], **seen
            ),
            "join": lambda: tickets.update_ticket(
                db, None, loose["id"], version=loose["version"],
                changes={"milestone_id": ref}, **who,
            ),
            "ticket": lambda: tickets.create_ticket(
                db, None, project="alpha", title="New", milestone_id=ref, held=True, **who
            ),
        }  # fmt: skip

    before = [tuple(r) for r in world.db.query("SELECT id, version, milestone_id FROM tickets")]
    for actor, ref, status in (
        ("ada", "ms_000000000000", 404),
        ("helper", ms["id"], 403),
        ("ada", ms["id"], 503),
    ):
        for name, write in writes(actor, ref).items():
            with pytest.raises(ApiError) as refused:
                write()
            assert refused.value.status == status, (name, actor)
    assert before == [
        tuple(r) for r in world.db.query("SELECT id, version, milestone_id FROM tickets")
    ]
    ms_before = {**dict(ms), "revision": ms["revision"] - 1}
    again, made = world.hand_off(ms_before, held)  # the same request once more
    assert (again, made) == (first, False)
    milestone_handoff.withdraw(
        world.db, None, ms["id"], first["id"], actor_id="ada", revision=ms["revision"]
    )
    back = tickets.get_ticket(world.db, held["id"])
    assert back["status"] == "backlog" and back["held_at"] == held["held_at"]
    ms = milestones.get_milestone(world.db, ms["id"])
    (out,) = milestone_members.detach_tickets(
        world.db, None, ms["id"], actor_id="ada", revision=ms["revision"],
        tickets=[(back["id"], back["version"])], reason="Not now",
    )  # fmt: skip
    assert out["milestone_id"] is None
    ms = milestones.get_milestone(world.db, ms["id"])
    ms = world.change(ms, state="cancelled")
    assert ms["state"] == "cancelled"
    lifecycle.use(world.db, {})
    empty = world.new("Never used")
    world.use(None)

    def tidy(act, row, **more):
        return act(world.db, None, row["id"], actor_id="ada", revision=row["revision"], **more)

    ms = tidy(milestones.move_milestone, ms, after_id=empty["id"])
    ms = tidy(milestones.archive_milestone, ms)
    assert ms["archived_at"] is not None
    assert tidy(milestones.restore_milestone, ms)["archived_at"] is None
    tidy(milestones.delete_milestone, empty)
    left = world.db.query("SELECT id FROM milestones")
    assert [r["id"] for r in left] == [ms["id"]]
