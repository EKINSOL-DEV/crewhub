"""Private project links and scope-preserving list reads, against the in-memory host."""

from dataclasses import replace

import pytest
from fastapi.routing import APIRoute

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake_application import application_routes
from crewhub_loops.domain import intake_store, plugin_receipts
from crewhub_loops.domain.intake_navigation import directory
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.tx import write_tx
from test_intake_service import ADMIN, BOTH, OTHER, PROJECT, REQUESTER, SECOND, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import mount


def test_directory_defaults_off_and_never_advertises_unapproved_destinations(app):
    assert not application_routes().routes
    seen = []
    host, request = mount(app, lambda change: seen.append(change.action) is None)
    nav = next(
        r.endpoint
        for r in application_routes(host).routes
        if isinstance(r, APIRoute) and r.name == "navigation"
    )
    assert nav(app, REQUESTER).projects == []
    [queue] = nav(app, TRIAGER).projects
    assert queue.pages == ["inbox"] and queue.destinations == ["planned"]
    assert queue.review_targets == [] and not queue.can_decline and not queue.can_classify
    assert "intake.admit" not in seen
    [owner] = nav(app, ADMIN).projects
    assert owner.pages == ["visibility", "policies", "prompts", "notices"]
    with pytest.raises(ApiError):
        nav(replace(app), TRIAGER)
    with pytest.raises(ApiError):
        nav(app, replace(TRIAGER, via="key"))
    plugin_receipts.record(app, ADMIN, request, decision="withdraw", expected_revision=2)
    assert nav(app, TRIAGER).projects == [] and nav(app, ADMIN).projects == []


def test_a_late_check_of_the_plugin_hides_no_tab_and_the_list_writes_nothing(app, monkeypatch):
    """Every page asks for the list: it may not wait for a plugin, nor for the write lock."""
    late = []

    def check(change):
        late.append(change.action)
        raise TimeoutError

    host, _ = mount(app, check, additional=("read_own",))
    nav = next(
        r.endpoint
        for r in application_routes(host).routes
        if isinstance(r, APIRoute) and r.name == "navigation"
    )
    monkeypatch.setattr(app.db, "write", None)
    assert [p.pages for p in nav(app, TRIAGER).projects] == [["inbox"]]
    assert [p.pages for p in nav(app, REQUESTER).projects] == [["requests"]]
    assert late == []
    monkeypatch.undo()
    with write_tx(app.db) as tx, pytest.raises(ApiError, match="could not check"):
        Intake(tx, TRIAGER, PROJECT, host).inbox()  # the page itself does ask, and says it


def test_restricted_directory_has_only_personal_requests_and_lists_check_the_host_once(app):
    seen = []
    host, _ = mount(
        app, lambda change: seen.append(change.action) is None, additional=("read_own",)
    )
    with write_tx(app.db) as tx:
        requester = Intake(tx, REQUESTER, PROJECT, host)
        worker = Intake(tx, TRIAGER, PROJECT, host)
        requester.submit("r1", "Spelling", "One")
        requester.submit("r2", "Title", "Two")
        Intake(tx, OTHER, PROJECT, host).submit("r3", "Hidden", "Other")
        [project] = directory(tx, REQUESTER, host).projects
        assert project.pages == ["requests"] and project.can_submit
        assert project.review_targets == [] and project.destinations == [] and not project.can_reply
        seen.clear()
        assert {row.request_id for row in requester.own()} == {"r1", "r2"}
        assert seen == ["intake.read_own"]
        assert {row.request.request_id for row in worker.inbox()} == {"r1", "r2", "r3"}
        assert seen == ["intake.read_own", "intake.ask"]
        with pytest.raises(ApiError, match="not_found"):
            requester.requester("r3")
        with pytest.raises(ApiError):
            requester.inbox()
        tx.execute("UPDATE project_plugins SET enabled=0 WHERE project_id=?", (PROJECT,))
        assert not directory(tx, REQUESTER, host).projects


def test_pending_links_name_only_current_proposals_for_a_different_reviewer(app):
    host, _ = mount(app, additional=("sensitive_review", "reclassify"))
    with write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Replace the heading")
        intake_store.append(
            tx,
            PROJECT,
            "r1",
            1,
            "assess",
            "leader",
            {
                "classes": ["database"],
                "request_revision": 1,
                "policy_revision": 0,
                "prompt_revision": 0,
            },
        )
        worker = Intake(tx, BOTH, PROJECT, host)
        worker.correct(worker.triage("r1").scope, frozenset({"copy"}), "Only labels change")
        worker.ask(worker.triage("r1").scope, "Internal", internal=True)
        assert not directory(tx, BOTH, host).projects[0].review_targets
        [project] = directory(tx, SECOND, host).projects
        assert project.pages == [] and project.review_targets == ["r1"]
        assert project.review_keys == {"r1": "AL-1"} and project.classes == {}
        assert project.waiting == 1
        assert "Internal" not in str(project.dump()) and "Title" not in str(project.dump())
        reviewer = Intake(tx, SECOND, PROJECT, host)
        reviewer.confirm_correction(reviewer.review_correction("r1").scope)
        assert not directory(tx, SECOND, host).projects


@pytest.mark.parametrize("damage", ["no start", "no title", "unreadable guardrails"])
def test_one_damaged_request_takes_no_tab_away_and_is_counted_as_waiting(app, damage):
    host, _ = mount(app, additional=("sensitive_review", "reclassify"))
    with write_tx(app.db) as tx:
        for name in ("r1", "r2"):
            Intake(tx, REQUESTER, PROJECT, host).submit(name, "Title", "Text")
        insert = "INSERT INTO p_intake_history VALUES (?,?,?,?,?,?,?,'2026-12-23T10:00:00.000Z')"
        if damage == "unreadable guardrails":
            row = ("@policy", 1, "publish_policy", "ada", '{"rules":{"Not Lower":"allow"}}')
        else:
            tx.execute("INSERT INTO p_intake_requests VALUES (?,'r3',99)", (PROJECT,))
            kind = "reply" if damage == "no start" else "submit"
            row = ("r3", 1, kind, "kim", "{}")
        tx.execute(insert, (PROJECT, "damaged", *row))
        [project] = directory(tx, TRIAGER, host).projects
        assert project.pages == ["inbox"]
        assert project.waiting == (2 if damage == "unreadable guardrails" else 3)
