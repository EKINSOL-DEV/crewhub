"""CL-862, Deploy: the package answers as the server decides, and a failed or missing package stops new deploys only.
In memory."""

import itertools
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.deploys import PressRequest
from crewhub_loops.domain import (
    deploys,
    features,
    lifecycle,
    milestone_members,
    milestones,
    ready_for_deploy,
)
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.domain.tickets import create_ticket, get_ticket, update_ticket
from crewhub_loops.hooks.nudge_views import DeployFacts
from crewhub_loops.timeutil import now_iso
from lifecycle_world import (
    asker,
    check_failure_is_local,
    compared,
    decide_with,
    failed,
    start_without,
)


def test_a_failed_package_stops_new_deploys_of_this_server_only():
    check_failure_is_local("deploy")


def test_a_missing_package_is_the_reason_beside_a_switch_that_is_on(project_db, monkeypatch):
    features.set_feature(
        project_db, None, "alpha", features.DEPLOY, True, revision=0, actor_id="ada"
    )
    _, rows = start_without("deploy", project_db, monkeypatch)
    row = next(r for r in rows if r.id == "deploy")
    assert (row.value, row.reason) == (True, "package_unavailable")


@pytest.fixture
def world(project_db):
    """Deploy is on and one deploy was asked for."""
    features.set_feature(project_db, None, "alpha", "deploy", True, revision=0, actor_id="ada")
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO deploys (id, project_id, state, repo, branch, sha, requested_by, requested_at)"
            " VALUES ('dp', 'pr_1', 'requested', 'team/app', 'main', ?, 'ada', ?)",
            ("a" * 40, now_iso()),
        )
    return project_db


def claim(db, revision=1):
    return deploys.claim_deploy(db, None, "dp", actor_id="leader", revision=revision)


def cancel(db, revision):
    return deploys.cancel_deploy(
        db, None, "dp", actor_id="ada", owner_user_id="ada", revision=revision
    )


def report(db, revision, state, outcome, sha=None, actor="leader"):
    return deploys.report_deploy(
        db, None, "dp", actor_id=actor, revision=revision, state=state, outcome=outcome,
        report="", failing=[], deployed_sha=sha,
    )  # fmt: skip


def test_the_package_gives_core_s_answer_for_every_step():
    ask = asker("deploy")
    states = ("requested", "running", "cancelling", "done", "cancelled")
    ends = [(state, outcome) for state, group in deploys._ENDS.items() for outcome in group]
    steps = [("claim", "", None), ("cancel", "", None), *(("report", *end) for end in ends)]
    for current, (operation, state, outcome), mine, pin in itertools.product(
        states, steps, (True, False), (True, False)
    ):
        facts = dict(
            operation=operation, current=current, report_state=state, outcome=outcome,
            claimed_by_actor=mine, matches_pin=pin,
        )  # fmt: skip
        own, answer = deploys.deploy_choices(facts), ask(DeployFacts(**facts))
        assert answer.refusal == next(iter(own.refusals), None), facts
        assert answer.refusal or answer.state == own.action, facts


def test_a_deploy_runs_through_the_package_and_core_keeps_the_pin(world):
    decide_with(world, "deploy")
    with pytest.raises(ApiError) as refused:
        report(world, 1, "running", None)
    assert refused.value.code == "not_claimer"
    assert claim(world)["state"] == "running"
    with pytest.raises(ApiError) as refused:
        report(world, 2, "done", "check_ok", "b" * 40)
    assert refused.value.code == "sha_mismatch"
    assert cancel(world, 2)["state"] == "cancelling"
    # it had finished anyway
    assert report(world, 3, "done", "check_ok", "a" * 40)["state"] == "done"


@pytest.mark.parametrize("answer", [("done", None), (None, "sha_mismatch"), (None, None)])
def test_an_answer_the_facts_do_not_support_changes_nothing_and_blocks_nothing(world, answer):
    decide_with(world, "deploy", ask=lambda *_: answer)
    assert claim(world)["state"] == "running"  # core's rule: work under way never waits
    with pytest.raises(ApiError) as refused:
        report(world, 2, "running", None, actor="someone")
    assert refused.value.code == "not_claimer"
    assert cancel(world, 2)["state"] == "cancelling"


def test_a_comparison_counts_differences_and_core_decides(world):
    right = decide_with(world, "deploy", "compare")
    claim(world)
    assert compared(right) == (1, 0, 0)
    wrong = decide_with(world, "deploy", "compare", ask=lambda *_: 1 / 0)
    assert cancel(world, 2)["state"] == "cancelling"
    assert compared(wrong) == (1, 1, 0)


def test_without_the_package_only_a_new_deploy_waits_and_rights_come_first(world, monkeypatch):
    state = SimpleNamespace(db=world, bus=None, services=failed("deploy"))
    monkeypatch.setattr(deploys, "_precheck", lambda *_: ({"id": "pr_1"}, None))

    def press(who):
        with pytest.raises(ApiError) as refused:
            deploys.request_deploy(
                state, "alpha", PressRequest(), actor_id=who, owner_user_id="ada"
            )
        return refused.value.status

    assert (press("leader"), press("ada")) == (403, 503)
    lifecycle.use(world, {"deploy": lifecycle.Decider("deploy", None, decides=True)})
    assert claim(world)["state"] == "running"
    assert cancel(world, 2)["state"] == "cancelling"
    assert report(world, 3, "cancelled", "cancelled")["state"] == "cancelled"


def test_deploy_start_failure_blocks_new_ready_labels_only(project_db):
    features.set_feature(
        project_db, None, "alpha", features.DEPLOY, True, revision=0, actor_id="ada"
    )
    mark = [AWAITING_DEPLOY_ID]
    create = dict(actor_id="ada", project="alpha", title="Waiting", status="in_progress")
    with pytest.raises(ApiError, match="unavailable"):
        create_ticket(project_db, None, **create, label_ids=mark, deploy_unavailable=True)
    ticket = create_ticket(project_db, None, **create)
    assert ticket["key"] == "AL-1"
    params = dict(actor_id="ada", version=ticket["version"], deploy_unavailable=True)
    with pytest.raises(ApiError, match="unavailable"):
        update_ticket(
            project_db, None, ticket["id"], **params, changes={"title": "New", "labels": mark}
        )
    with pytest.raises(ApiError, match="unavailable"):
        ready_for_deploy.set_ready(project_db, None, ticket["id"], **params, ready=True)
    assert get_ticket(project_db, ticket["id"]) == ticket
    ready = ready_for_deploy.set_ready(
        project_db, None, ticket["id"], actor_id="ada", version=ticket["version"], ready=True
    )
    params["version"] = ready["version"]
    assert ready_for_deploy.set_ready(project_db, None, ticket["id"], **params, ready=True) == ready
    assert (
        update_ticket(project_db, None, ticket["id"], **params, changes={"labels": mark}) == ready
    )
    update_ticket(project_db, None, ticket["id"], **params, changes={"labels": []})
    assert not ready_for_deploy.ready_tickets(project_db, ticket["project_id"])


def test_held_ticket_creation_cannot_add_a_ready_label_during_deploy_failure(project_db):
    features.set_feature(
        project_db, None, "alpha", features.MILESTONES, True, revision=0, actor_id="ada"
    )
    ms = milestones.create_milestone(project_db, None, "alpha", actor_id="ada", title="Delivery")
    with pytest.raises(ApiError, match="unavailable"):
        milestone_members.create_held_ticket(
            project_db,
            None,
            ms["id"],
            actor_id="ada",
            title="Prepared",
            label_ids=[AWAITING_DEPLOY_ID],
            deploy_unavailable=True,
        )
