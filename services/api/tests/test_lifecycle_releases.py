"""CL-862, Releases: the package answers as the server decides, and a failed or missing package stops new releases
only: what a person already asked for still finishes. In memory."""

import itertools
from dataclasses import fields

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import features, lifecycle, release_actions, releases
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.nudge_views import ReleaseFacts
from lifecycle_world import asker, check_failure_is_local, decide_with, start_without


@pytest.fixture
def draft(project_db):
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    done = create_ticket(
        project_db, None, actor_id="ada", project="alpha", title="T", status="done"
    )
    return releases.create_release(
        project_db,
        None,
        "alpha",
        actor_id="ada",
        snapshot=[(done["id"], done["version"])],
        public_url="https://example.invalid",
    )


def test_a_failed_package_stops_new_releases_of_this_server_only():
    check_failure_is_local("releases")


def test_a_missing_package_is_the_reason_and_reports_lose_what_they_need(project_db, monkeypatch):
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    _, rows = start_without("releases", project_db, monkeypatch)
    by_id = {r.id: r for r in rows}
    assert by_id["releases"].reason == "package_unavailable"
    assert not by_id["release-report"].meta.dependencies[0].satisfied


def missing(db):
    lifecycle.use(db, {"releases": lifecycle.Decider("releases", None, decides=True)})


def request(db, row):
    return release_actions.request_publish(
        db, None, row["id"], actor_id="ada", revision=row["revision"]
    )


def withdraw(db, row):
    return release_actions.withdraw_publish_request(
        db, None, row["id"], actor_id="ada", revision=row["revision"]
    )


def publish(db, row, actor="leader", force=False):
    return release_actions.publish_release(
        db, None, row["id"], actor_id=actor, is_admin=actor == "ada", force=force,
        revision=row["revision"],
    )  # fmt: skip


def write_notes(db, row):
    with db.write() as conn:
        conn.execute("UPDATE releases SET notes_text = 'Private text' WHERE id = ?", (row["id"],))


def code_of(call, *args, **more):
    with pytest.raises(ApiError) as refused:
        call(*args, **more)
    return refused.value.code


def test_the_package_gives_core_s_answer_for_every_step():
    ask = asker("releases")
    names = [f.name for f in fields(ReleaseFacts) if f.name != "operation"]
    for operation in ("request", "withdraw", "publish"):
        for values in itertools.product((True, False), repeat=len(names)):
            facts = {"operation": operation, **dict(zip(names, values, strict=True))}
            own, answer = release_actions.release_choices(facts), ask(ReleaseFacts(**facts))
            assert answer.refusal == next(iter(own.refusals), None), facts
            assert answer.refusal or answer.action == own.action, facts


def test_a_release_is_published_through_the_package(project_db, draft):
    judge = decide_with(project_db, "releases")
    opened = request(project_db, draft)
    assert opened["publish_requested_at"] is not None
    assert code_of(publish, project_db, opened) == "notes_required"
    opened = request(project_db, withdraw(project_db, opened))
    write_notes(project_db, draft)
    with write_tx(project_db) as tx:
        assert "Private" not in repr(release_actions.release_facts(tx, opened, "publish"))
    assert publish(project_db, opened)["state"] == "published"
    assert get_ticket(project_db, draft["ticket_id"])["status"] == "review"
    assert judge.decides and not judge.missing


@pytest.mark.parametrize("answer", [("publish", None), (None, "version_required"), (None, None)])
def test_an_answer_the_facts_do_not_support_starts_nothing_new(project_db, draft, answer):
    decide_with(project_db, "releases", ask=lambda *_: answer)
    assert code_of(request, project_db, draft) == "unavailable"
    lifecycle.use(project_db, {})
    opened = request(project_db, draft)
    decide_with(project_db, "releases", ask=lambda *_: answer)
    assert code_of(publish, project_db, opened) == "notes_required"  # core's rule, not "publish"
    assert withdraw(project_db, opened)["publish_requested_at"] is None


def test_a_comparison_counts_differences_and_core_decides(project_db, draft):
    right = decide_with(project_db, "releases", "compare")
    opened = request(project_db, draft)
    assert (right.asked, right.differed) == (1, 0)
    wrong = decide_with(project_db, "releases", "compare", ask=lambda *_: ("publish", None))
    assert withdraw(project_db, opened)["publish_requested_at"] is None
    assert (wrong.asked, wrong.differed) == (1, 1)


def test_without_the_package_what_was_asked_finishes_and_nothing_new_starts(project_db, draft):
    missing(project_db)
    assert code_of(request, project_db, draft) == "unavailable"
    assert code_of(publish, project_db, draft) == "publish_not_requested"  # the right comes first
    assert code_of(publish, project_db, draft, actor="ada", force=True) == "unavailable"
    lifecycle.use(project_db, {})
    opened = request(project_db, draft)
    missing(project_db)
    assert request(project_db, opened) == opened
    opened_again = withdraw(project_db, opened)
    lifecycle.use(project_db, {})
    opened = request(project_db, opened_again)
    write_notes(project_db, draft)
    missing(project_db)
    result = publish(project_db, opened)
    assert result["state"] == "published" and publish(project_db, result) == result
    with project_db.write() as conn:
        conn.execute("UPDATE projects SET app_note = 'own'")

    def tidy(act, **more):
        row = releases.get_release(project_db, draft["id"])
        who = dict(actor_id="ada", is_admin=True, revision=row["revision"])
        return act(project_db, None, row["id"], **who, **more)

    assert tidy(release_actions.patch_release, title="A better name")["title"] == "A better name"
    noted = tidy(release_actions.record_app_note, url=None, skipped="Not needed")
    assert noted["app_note_skipped"] == "Not needed"
    tidy(releases.delete_release)
    assert releases.get_release(project_db, draft["id"])["deleted_at"] is not None


def test_a_new_draft_waits_for_the_package_after_the_project_was_found(project_db):
    missing(project_db)
    make = dict(actor_id="ada", snapshot=[("t_1", 1)], public_url="https://example.invalid")
    assert code_of(releases.create_release, project_db, None, "nowhere", **make) == "not_found"
    assert code_of(releases.create_release, project_db, None, "alpha", **make) == "feature_off"
    features.set_feature(project_db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    assert code_of(releases.create_release, project_db, None, "alpha", **make) == "unavailable"
