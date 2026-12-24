"""Revalidation at a real project write and on the two switch adapters."""

import asyncio
from dataclasses import replace

import pytest

from crewhub_loops import semver
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import plugin_checks
from crewhub_loops.domain.plugin_permissions import Change, checked_write
from crewhub_loops.domain.plugins import state_of
from crewhub_loops.plugins.loader import _switched_on
from test_plugin_permissions import ADMIN, MEMBER, _install, _switch
from test_plugin_permissions import app as app
from test_plugin_receipts import approve, declared, mount, opt_in
from test_plugin_reviews import _decision, _row, decide_access


@pytest.fixture(autouse=True)
def inline_checks(monkeypatch):
    """Run callbacks on the test thread. Timeouts use a fake clock or a held result."""

    class Inline:
        def __init__(self, *, target, daemon):
            assert daemon
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(plugin_checks, "Thread", Inline)


def propose(app: AppState) -> None:
    with checked_write(app, MEMBER, "pr_1", "demo", action="comment.create", status="review") as tx:
        tx.execute("INSERT INTO p_demo_log VALUES ('proposed')")


def cancelled(_: Change) -> bool:
    raise asyncio.CancelledError("private diagnostic")


@pytest.mark.parametrize("route", ["features", "plugins"])
def test_cancelled_check_cannot_trap_an_admin(app: AppState, route: str) -> None:
    _install(app)
    request = mount(app, declared(), check=cancelled, off=cancelled)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="Plugin demo could not check"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")
    _switch(app, route, False, 1)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)


def test_cancelled_notification_leaves_a_normal_success(app: AppState, caplog) -> None:
    _install(app)
    request = mount(app, declared(guard=False))
    approve(app, request)
    item = app.services["plugins"].get("demo")
    item.permission_policy = replace(item.permission_policy, notify=cancelled)
    propose(app)
    assert len(app.db.query("SELECT * FROM p_demo_log")) == 1
    assert "notification failed" in caplog.text and "private diagnostic" not in caplog.text


def test_a_stale_on_mirror_cannot_admit_a_write(app: AppState) -> None:
    _install(app)
    request = mount(app, declared(guard=False))
    approve(app, request)
    _switch(app, "plugins", False, 1)
    assert app.feature_states.verify(app.db, "pr_1")
    with app.db.write() as conn:
        conn.execute(
            "UPDATE project_feature_state SET enabled=1 WHERE project_id='pr_1' AND feature_id='demo'"
        )
    with pytest.raises(ApiError, match="unavailable"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")
    assert app.feature_states.unclean() == ["pr_1"]


@pytest.mark.parametrize("change", ["version", "hooks"])
def test_an_open_review_does_not_follow_a_replaced_version(app: AppState, change: str) -> None:
    _install(app)
    original = mount(app, declared(guard=False))
    decision = _decision(_row(app), "approve")
    new = declared(guard=False)
    if change == "version":
        new = new.model_copy(update={"version": "1.0.1"})
    else:
        new = new.model_copy(
            update={"requires": new.requires.model_copy(update={"hooks": ">=2.1.0"})}
        )
    updated = mount(app, new)
    assert original.plugin != updated.plugin
    with pytest.raises(ApiError, match="changed"):
        decide_access(app, "alpha", "demo", "stable", decision, ADMIN)
    assert not _switched_on(app, "pr_1", "demo")


def test_a_saved_on_switch_does_not_authorize_wider_access(app: AppState) -> None:
    _install(app)
    approve(app, mount(app, declared(guard=False)))
    assert _switched_on(app, "pr_1", "demo")
    broader = declared(guard=False, extra=True).model_copy(update={"version": "2.0.0"})
    mount(app, broader)
    assert state_of(app.db, "pr_1", "demo") == (True, 1)
    assert not _switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="needs admin approval"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")


def test_repeated_prerelease_bounds_do_not_multiply_work_under_the_write_lock(monkeypatch):
    # Count parsing work, never wall time. Every named prerelease core still matters.
    count = 0
    parse = semver.parse

    def counted(version):
        nonlocal count
        count += 1
        return parse(version)

    monkeypatch.setattr(semver, "parse", counted)
    terms = [f">=1.0.{i}-beta" for i in range(24)]
    assert semver.includes_range(">=1.0.0 <2.0.0", " ".join([*terms, ">=1.1.0", "<2.0.0"]))
    assert count < 64 * len(terms)


@pytest.mark.parametrize("route", ["features", "plugins"])
def test_admin_can_recover_from_a_lost_guard_without_the_owner(app: AppState, route: str) -> None:
    _install(app)
    request = mount(app, declared(), off=None)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="Plugin demo is missing"):
        _switch(app, route, False, 1)
    assert state_of(app.db, "pr_1", "demo") == (True, 1)
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "revoke"), ADMIN)
    _switch(app, route, False, 1)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)


def test_late_allow_cannot_commit_after_the_review_budget(app: AppState, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(plugin_checks, "monotonic", lambda: now[0])

    def late(_: Change) -> bool:
        now[0] += 60
        return True

    _install(app)
    request = mount(app, declared(), check=late)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="could not check"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")


def test_stalled_work_releases_the_writer_and_never_queues_more(app: AppState, monkeypatch) -> None:
    from concurrent.futures import Future
    from threading import BoundedSemaphore

    pending = []

    class Held:
        def __init__(self, *, target, daemon):
            assert daemon
            self.target = target

        def start(self):
            pending.append(self.target)

    class Interrupted(Future):
        def result(self, timeout):
            assert timeout is not None and 0 <= timeout <= 0.1
            raise TimeoutError

    monkeypatch.setattr(plugin_checks, "Thread", Held)
    monkeypatch.setattr(plugin_checks, "_slots", BoundedSemaphore(1))
    monkeypatch.setattr(plugin_checks, "Future", Interrupted)
    _install(app)
    request = mount(app, declared())
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="could not check"):
        propose(app)
    with pytest.raises(ApiError, match="check timed out"):
        _switch(app, "plugins", False, 1)
    assert len(pending) == 1
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "revoke"), ADMIN)
    _switch(app, "plugins", False, 1)
    pending.pop()()
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    assert not app.db.query("SELECT * FROM p_demo_log")


def test_all_checks_of_one_change_together_get_a_tenth_of_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one writer of the database waits for them, and so does everybody else who writes."""
    monkeypatch.setattr(plugin_checks, "monotonic", lambda: 10.0)
    assert plugin_checks.deadline() == 10.1


def test_a_late_crash_is_not_a_timely_switch_decision(app: AppState, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(plugin_checks, "monotonic", lambda: now[0])

    def late(_: Change) -> bool:
        now[0] += 60
        raise asyncio.CancelledError

    _install(app)
    request = mount(app, declared(), off=late)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="check timed out"):
        _switch(app, "plugins", False, 1)
    assert state_of(app.db, "pr_1", "demo") == (True, 1)


def test_a_stale_dependency_cannot_grant_an_otherwise_valid_write(app: AppState) -> None:
    from crewhub_loops.domain.feature_enablement import Graph
    from test_feature_enablement import switch_plugin

    _install(app)
    manifest = declared(guard=False)
    manifest.requires.features["other"] = ">=1.0.0"
    request = mount(app, manifest)
    approve(app, request)
    other = declared(guard=False).model_copy(update={"id": "other"})
    app.services["plugins"].enablement_graph = Graph({"demo": manifest, "other": other})
    switch_plugin(app.db, "pr_1", "other", False)
    assert app.feature_states.verify(app.db, "pr_1")
    with app.db.write() as conn:
        conn.execute(
            "UPDATE project_feature_state SET enabled=1 WHERE project_id='pr_1' AND feature_id='other'"
        )
    with pytest.raises(ApiError, match="unavailable"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")
    switch_plugin(app.db, "pr_1", "other", True)
    propose(app)
    assert len(app.db.query("SELECT * FROM p_demo_log")) == 1


def test_a_worker_exit_cannot_leak_or_commit(app: AppState, caplog) -> None:
    def stop(_: Change) -> bool:
        raise SystemExit("private diagnostic")

    _install(app)
    request = mount(app, declared(), check=stop)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="could not check"):
        propose(app)
    assert not app.db.query("SELECT * FROM p_demo_log")
    assert "private diagnostic" not in caplog.text
