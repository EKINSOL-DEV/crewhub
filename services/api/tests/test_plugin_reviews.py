"""A signed-in admin reviews the installed declaration in the intended project."""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.plugins import decide_access, list_plugins, review_plugins
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import PluginDecision, PluginDecisionRequest, PluginReviewOut
from crewhub_loops.domain.plugins import state_of
from crewhub_loops.plugins.loader import PluginRegistry, _switched_on
from test_plugin_permissions import ADMIN, MEMBER, OWNER, _install
from test_plugin_permissions import app as app
from test_plugin_receipts import declared, mount


def _decision(row: PluginReviewOut, action: PluginDecision) -> PluginDecisionRequest:
    return PluginDecisionRequest(decision=action, revision=row.revision, comparison=row.comparison)


def _row(app: AppState, who: Principal = ADMIN, slug: str = "alpha") -> PluginReviewOut:
    (row,) = review_plugins(app, slug, who).reviews
    return row


def test_a_guard_needs_a_separate_owner_action_and_can_be_withdrawn(app: AppState) -> None:
    _install(app)
    app.services["plugin_secrets"].key_state.return_value = "missing"
    assert not list_plugins(app, OWNER).has_plugin_reviews
    mount(app, declared())
    assert list_plugins(app, OWNER).dump()["hasPluginReviews"] is True
    assert not list_plugins(app, OWNER, "alpha").has_plugin_reviews
    before = _row(app, OWNER)
    assert before.state == "pending" and before.actions == ["approve"]
    assert before.requested and before.requested.before_disable == "busy"
    (permission,) = before.requested.permissions
    assert permission.status == "review" and permission.required == ["classify"]
    assert before.requested.hooks_range == ">=2.0.0"
    assert not _switched_on(app, "pr_1", "demo")

    def decide(row: PluginReviewOut, action: PluginDecision, actor: Principal = OWNER) -> int:
        return decide_access(app, "alpha", "demo", "stable", _decision(row, action), actor).revision

    with pytest.raises(ApiError, match="cannot accept"):
        decide(before, "opt_in")
    assert decide(before, "approve", ADMIN) == 1
    assert _row(app).actions == ["revoke"]
    waiting = _row(app, OWNER)
    assert waiting.state == "consent" and waiting.actions == ["opt_in", "revoke"]
    assert not _switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="owner"):
        decide(waiting, "opt_in", ADMIN)
    assert decide(waiting, "opt_in") == 2
    assert _switched_on(app, "pr_1", "demo")
    ready = _row(app, OWNER)
    assert ready.state == "ready" and ready.actions == ["revoke", "withdraw"]
    with pytest.raises(ApiError, match="owner"):
        decide(ready, "withdraw", ADMIN)
    assert decide(ready, "withdraw") == 3
    assert not _switched_on(app, "pr_1", "demo")
    assert decide(_row(app), "revoke", ADMIN) == 4
    assert _row(app).state == "pending" and state_of(app.db, "pr_1", "demo") == (True, 1)
    events = app.db.query(
        "SELECT actor_id, outcome, target_id FROM audit_entries WHERE action='plugins.review' ORDER BY id"
    )
    assert [tuple(row) for row in events] == [
        (ADMIN.id, "approve", "pr_1"),
        (OWNER.id, "opt_in", "pr_1"),
        (OWNER.id, "withdraw", "pr_1"),
        (ADMIN.id, "revoke", "pr_1"),
    ]


def test_a_version_that_starts_to_listen_is_shown_and_approved_again(app: AppState) -> None:
    _install(app)
    mount(app, declared(guard=False))
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "approve"), ADMIN)
    mount(app, declared(guard=False, listens=True))
    row = _row(app)
    assert row.requested and row.approved
    assert (row.state, row.requested.listens, row.approved.listens) == ("stale", True, False)
    decide_access(app, "alpha", "demo", "stable", _decision(row, "approve"), ADMIN)
    assert _row(app).state == "ready"
    mount(app, declared(guard=False))
    row = _row(app)
    assert row.requested and row.approved
    assert (row.state, row.requested.listens, row.approved.listens) == ("ready", False, True)


@pytest.mark.parametrize(
    "actor",
    [
        MEMBER,
        replace(MEMBER, role="admin"),
        replace(ADMIN, via="key"),
        replace(OWNER, bound_user="ada"),
    ],
)
def test_a_session_and_current_account_are_required_before_project_lookup(
    app: AppState, actor: Principal
) -> None:
    mount(app, declared(guard=False))
    body = _decision(_row(app), "approve")
    with pytest.raises(ApiError) as get:
        review_plugins(app, "absent", actor)
    with pytest.raises(ApiError) as put:
        decide_access(app, "absent", "demo", "stable", body, actor)
    assert get.value.code == put.value.code == "forbidden"
    assert _row(app).revision == 0
    _install(app)
    mount(app, declared(guard=False))
    app.services["plugin_secrets"].key_state.return_value = "missing"
    assert not list_plugins(app, actor).has_plugin_reviews


def test_a_review_cannot_move_across_projects_channels_or_reloads(app: AppState) -> None:
    _install(app)
    mount(app, declared(guard=False))
    first = _row(app)
    body = _decision(first, "approve")
    for field in ("owner", "permissions", "actor", "channel"):
        with pytest.raises(ValidationError):
            PluginDecisionRequest.model_validate({**body.dump(), field: "claimed"})
    with pytest.raises(ApiError, match="Review access"):
        decide_access(app, "beta", "demo", "stable", body, ADMIN)
    with pytest.raises(ApiError, match="No plugin access"):
        decide_access(app, "alpha", "demo", "beta", body, ADMIN)
    mount(app, declared(guard=False, extra=True))
    with pytest.raises(ApiError, match="Review access"):
        decide_access(app, "alpha", "demo", "stable", body, ADMIN)
    assert _row(app).revision == 0 and _row(app, ADMIN, "beta").revision == 0
    mount(app, declared(guard=False))
    decide_access(app, "alpha", "demo", "stable", body, ADMIN)
    with pytest.raises(ApiError, match="Review access"):
        decide_access(app, "alpha", "demo", "stable", body, ADMIN)
    mount(app, declared(guard=False, extra=True))
    grown = _row(app)
    assert grown.state == "stale" and grown.actions == ["approve", "revoke"]
    assert grown.approved and len(grown.approved.permissions) == 1
    assert grown.requested and len(grown.requested.permissions) == 2


def test_a_departed_plugin_or_channel_stays_revocable(app: AppState) -> None:
    _install(app)
    mount(app, declared(guard=False))
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "approve"), ADMIN)
    mount(app, declared(channel="nightly", guard=False))
    current, old = review_plugins(app, "alpha", OWNER).reviews
    assert current.channel == "nightly" and current.state == "pending"
    assert old.channel == "stable" and old.state == "historical" and old.actions == ["revoke"]
    app.services["plugins"] = PluginRegistry()
    assert _row(app) == old
    app.services["plugin_secrets"].key_state.return_value = "missing"
    assert list_plugins(app, ADMIN).has_plugin_reviews
    with app.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_1'")
    assert not list_plugins(app, ADMIN).has_plugin_reviews
    with app.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at=NULL WHERE id='pr_1'")
    assert list_plugins(app, ADMIN).has_plugin_reviews
    with pytest.raises(ApiError, match="cannot accept"):
        decide_access(app, "alpha", "demo", "stable", _decision(old, "approve"), ADMIN)
    decide_access(app, "alpha", "demo", "stable", _decision(old, "revoke"), ADMIN)
    assert not review_plugins(app, "alpha", ADMIN).reviews
    assert not list_plugins(app, ADMIN).has_plugin_reviews


def test_a_review_cannot_authorize_an_ordinary_veto_or_inactive_roles(app: AppState) -> None:
    _install(app)
    mount(app, declared(), trusted=False)
    assert _row(app, OWNER).state == "unavailable"
    mount(app, declared(), off=None)
    assert _row(app, OWNER).state == "unavailable"
    mount(app, declared(guard=False))
    before = _row(app)
    with app.db.write() as conn:
        conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    with pytest.raises(ApiError, match="cannot accept"):
        decide_access(app, "alpha", "demo", "stable", _decision(before, "approve"), OWNER)
    after = _row(app)
    assert after.state == "inactive" and not after.actions and after.revision == 0


def _assert_recovery(error: ApiError) -> None:
    assert "Settings > Plugins" in error.message
    assert "stable" in error.message
    assert 'admin can choose "Revoke access"' in error.message
    assert 'owner can choose "Withdraw blocking checks"' in error.message
    assert "retry switch-off" in error.message


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize("cause", ["missing", "unbounded", "deadline"])
def test_a_stalled_check_cannot_run_after_explicit_withdrawal(
    app: AppState, route: str, cause: str
) -> None:
    from test_plugin_permissions import _switch

    _install(app)
    calls: list[str] = []

    def interrupted(*_: object) -> bool:
        calls.append("dispatch")
        raise TimeoutError("private diagnostic")

    def unexpected(_: object) -> bool:
        pytest.fail("A lost check runner fell back to an SDK callback")

    mount(app, declared(), off=unexpected)
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "approve"), ADMIN)
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app, OWNER), "opt_in"), OWNER)
    if cause == "missing":
        mount(app, declared(), off=None)
    else:
        app.services["plugins"].get("demo").guard_dispatch = (
            interrupted if cause == "deadline" else None
        )
    with pytest.raises(ApiError, match="Plugin demo") as stopped:
        _switch(app, route, False, 1)
    assert stopped.value.code == "conflict" and "private diagnostic" not in str(stopped.value)
    _assert_recovery(stopped.value)
    assert _row(app).actions == ["revoke"]
    assert state_of(app.db, "pr_1", "demo") == (True, 1)
    row = _row(app, OWNER)
    assert "withdraw" in row.actions
    decide_access(app, "alpha", "demo", "stable", _decision(row, "withdraw"), OWNER)
    _switch(app, route, False, 1)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    assert calls == (["dispatch"] if cause == "deadline" else [])


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_a_removed_declaration_can_be_retired_and_replaced_without_inheriting_access(
    app: AppState, route: str
) -> None:
    from test_plugin_permissions import _switch

    _install(app)
    prior = app.services["plugins"]
    mount(app, declared())
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "approve"), ADMIN)
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app, OWNER), "opt_in"), OWNER)
    assert _switched_on(app, "pr_1", "demo")
    app.services["plugins"] = prior
    item = prior.get("demo")
    item.guard_owner = item.context
    row = _row(app)
    assert row.state == "restore" and row.requested is None and row.actions == ["revoke"]
    assert not _switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="missing its switch-off check") as stopped:
        _switch(app, route, False, 1)
    _assert_recovery(stopped.value)
    decide_access(app, "alpha", "demo", "stable", _decision(row, "revoke"), ADMIN)
    assert _row(app).state == "restore" and not _row(app).actions
    app.services["plugin_secrets"].key_state.return_value = "missing"
    assert list_plugins(app, ADMIN).has_plugin_reviews
    _switch(app, route, False, 1)
    with pytest.raises(ApiError, match="Restore a version"):
        _switch(app, route, True, 2)
    assert not _switched_on(app, "pr_1", "demo")
    mount(app, declared(guard=False))
    restored = _row(app)
    assert restored.state == "pending" and restored.revision == 3
    with pytest.raises(ApiError, match="needs admin approval"):
        _switch(app, route, True, 2)
    decide_access(app, "alpha", "demo", "stable", _decision(restored, "approve"), ADMIN)
    _switch(app, route, True, 2)
    assert _switched_on(app, "pr_1", "demo") and _row(app).state == "ready"
