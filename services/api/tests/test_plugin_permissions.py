"""Offline behavior of scoped SDK 2 approval and the proposed write transaction."""

from dataclasses import replace
from pathlib import Path
from typing import get_args
from unittest.mock import Mock

import pytest
from fastapi import APIRouter

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import feature_catalogue, plugins
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.common import Status
from crewhub_loops.contracts.feature_catalogue import PutFeatureStateRequest
from crewhub_loops.contracts.plugins import Channel, PluginManifest, PluginSwitchRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.plugin_permissions import (
    AccessRequest,
    Approval,
    Change,
    GuardConsent,
    Permission,
    PluginPolicy,
    checked_write,
    require_ready,
)
from crewhub_loops.domain.plugins import state_of
from crewhub_loops.domain.tx import Tx
from crewhub_loops.hooks.errors import Refusal
from crewhub_loops.plugins import fit, loader_state
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.semver import includes_range
from crewhub_loops.settings import Settings

OWNER = Principal("ada", "user", "", "session", role="admin")
ADMIN = replace(OWNER, id="kim")
MEMBER = replace(OWNER, id="sam", role="member")
CHECK = frozenset({"classification"})
RULE = Permission("comment.create", "review", CHECK, CHECK)
KEY = ("demo", "classification")


def _manifest(channel: Channel = "stable") -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": "1.0.0",
            "channel": channel,
            "commands": ["comment.create"],
            "requires": {"hooks": ">=2.0.0"},
        }
    )


@pytest.fixture
def app(project_db: Database, monkeypatch: pytest.MonkeyPatch) -> AppState:
    """The roles are on here, so only a plugin of our own can be switched on: `demo` and `other`
    count as ours. These tests are about approvals, not about whose plugin it is."""
    monkeypatch.setattr(fit, "OURS", fit.OURS | {"demo", "other"})
    with project_db.write() as conn:
        for actor in (ADMIN, MEMBER):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?, 'user', ?, 't')",
                (actor.id, actor.id),
            )
            conn.execute(
                "INSERT INTO users (principal_id,role,updated_at) VALUES (?, ?, 't')",
                (actor.id, actor.role),
            )
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at) VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
        conn.execute("CREATE TABLE p_demo_log (value TEXT)")
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), project_db, Bus())


def _install(app: AppState) -> AccessRequest:
    manifest = _manifest()
    ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
    app.services["plugins"] = PluginRegistry({"demo": Installed(manifest, Path(), context=ctx)})
    app.services["plugins"].enablement_graph = Graph({"demo": manifest})
    with app.db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1, 'seed1', 'ada', 't')")
        conn.execute(
            "INSERT INTO global_features (key, value, updated_at, updated_by) VALUES ('roles_enforced', 'true', 't', 'ada')"
        )
        for pid in ("pr_1", "pr_2"):
            conn.execute(
                "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at) VALUES (?,1,'seed1','seed','ada','t')",
                (pid,),
            )
            conn.execute("INSERT INTO project_plugins VALUES (?, 'demo', 1, 1, 't', 'ada')", (pid,))
        conn.execute(
            "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev) VALUES ('pr_1', 'sam', 'contributor', 'standard', 1)"
        )
    store = Mock(spec=SecretStore)
    store.status.return_value = []
    store.stored.return_value = []
    app.services["plugin_secrets"] = store
    return AccessRequest("pr_1", loader_state.of(ctx).reviewed, (RULE,))


@pytest.mark.parametrize("channel", get_args(Channel))
def test_every_channel_needs_a_distinct_owner_choice_for_vetoes(
    app: AppState, channel: Channel
) -> None:
    request = AccessRequest("pr_1", ReviewedManifest.of(_manifest(channel)), (RULE,))
    approval = Approval(app, OWNER, request)
    consent = GuardConsent(app, OWNER, request)
    checks = {KEY: lambda _: True}
    ordinary = replace(request, permissions=(Permission("comment.create"),))
    ordinary_approval = Approval(app, ADMIN, ordinary)
    with app.db.reading() as reader:
        with pytest.raises(ApiError, match="demo needs owner"):
            require_ready(app, reader, request, approval=approval, consent=None, checks=checks)
        with pytest.raises(ApiError, match="demo needs admin"):
            require_ready(app, reader, request, approval=None, consent=consent, checks=checks)
        require_ready(app, reader, request, approval=approval, consent=consent, checks=checks)
        require_ready(app, reader, ordinary, approval=ordinary_approval, consent=None, checks={})


def test_approval_is_rechecked_against_accounts_and_the_original_scope(app: AppState) -> None:
    request = AccessRequest("pr_1", ReviewedManifest.of(_manifest()), (RULE,))
    for actor in (
        MEMBER,
        replace(MEMBER, role="admin"),
        replace(OWNER, kind="agent", via="key", key_scope="admin"),
        replace(OWNER, via="key"),
        replace(OWNER, restricted=True),
        replace(OWNER, bound_user="ada"),
    ):
        with pytest.raises(ApiError):
            Approval(app, actor, request)
        with pytest.raises(ApiError):
            GuardConsent(app, actor, request)
    with pytest.raises(ApiError, match="owner"):
        GuardConsent(app, ADMIN, request)
    approval = Approval(app, ADMIN, request)
    consent = GuardConsent(app, OWNER, request)
    with app.db.reading() as reader:
        for changed in (
            replace(request, project_id="pr_2"),
            replace(request, plugin=replace(request.plugin, id="other")),
            replace(request, plugin=replace(request.plugin, channel="nightly")),
        ):
            with pytest.raises(ApiError, match="admin approval"):
                require_ready(app, reader, changed, approval=approval, consent=consent, checks={})
    with app.db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='kim'")
    with pytest.raises(ApiError, match="Admin only"), app.db.reading() as reader:
        require_ready(app, reader, request, approval=approval, consent=consent, checks={})


def test_reapproval_follows_access_growth_including_weaker_protections() -> None:
    manifest = _manifest()
    manifest.requires.features["tickets"] = ">=1.0.0 <2.0.0"
    old = AccessRequest("pr_1", ReviewedManifest.of(manifest), (RULE, Permission("ticket.create")))
    manifest.commands.clear()
    manifest.requires.features["tickets"] = ">=1.1.0 <2.0.0"
    manifest.requires.features["another"] = ">=1.0.0"
    narrow = AccessRequest("pr_1", ReviewedManifest.of(manifest), (RULE,))
    assert old.covers(narrow)
    assert not narrow.covers(old)
    assert old.plugin.commands == ("comment.create",)
    assert old.covers(replace(old, permissions=old.permissions[::-1]))
    for changed in (
        replace(old, plugin=replace(old.plugin, prerequisites=())),
        replace(old, plugin=replace(old.plugin, prerequisites=(("tickets", ">=1.0.0"),))),
        replace(old, plugin=replace(old.plugin, commands=("audit.record",))),
        replace(old, plugin=replace(old.plugin, host_tasks=("new.task",))),
        replace(old, plugin=replace(old.plugin, hosts=("new.example",))),
        replace(old, plugin=replace(old.plugin, installation_wide=("/status",))),
        replace(old, plugin=replace(old.plugin, secrets=("new",))),
        replace(old, before_disable="veto"),
        replace(old, permissions=(replace(RULE, status="planned"),)),
        replace(old, permissions=(replace(RULE, guards=CHECK | {"extra"}),)),
        replace(old, permissions=(replace(RULE, required=frozenset()),)),
        replace(old, permissions=(Permission("comment.create", "review"),)),
    ):
        assert not old.covers(changed)


def test_a_check_that_becomes_required_asks_a_new_approval() -> None:
    """A required check that is broken stops the work, so no update may give itself that."""
    old = AccessRequest(
        "pr_1", ReviewedManifest.of(_manifest()), (replace(RULE, required=frozenset()),)
    )
    assert old.covers(old)
    assert not old.covers(replace(old, permissions=(RULE,)))


def test_ranges_compare_actual_releases_and_prereleases() -> None:
    assert includes_range(">=1.2.0 <2.0.0", "1.2.0+build")
    assert includes_range(">1.9.9", ">=1.9.10 <1.10.0")
    assert not includes_range(">1.9.9", ">=1.9.9")
    assert not includes_range(">=1.2.0 <2.0.0", ">=1.2.0 <2.0.0-beta.3")
    assert not includes_range("<=1.2.0-beta.2", "<1.2.0-beta.3")
    assert includes_range(">1.2.0-beta.2", ">=1.2.0-beta.2.0")
    assert not includes_range("1.2.0", ">=1.2.0")


def _intake(app: AppState, *, reserved: bool) -> Installed:
    _install(app)
    manifest = _manifest().model_copy(update={"id": "intake"})
    ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
    item = Installed(manifest, Path(), context=ctx, guard_owner=ctx if reserved else None)
    registry = app.services["plugins"]
    registry.installed["intake"] = item
    registry.enablement_graph = Graph({"demo": registry.get("demo").manifest, "intake": manifest})
    return item


def test_intake_cannot_be_enabled_by_omitting_its_checks(app: AppState) -> None:
    item = _intake(app, reserved=True)
    request = AccessRequest("pr_1", ReviewedManifest.of(item.manifest), ())
    approval = Approval(app, ADMIN, request)
    with pytest.raises(ApiError, match="intake needs"), app.db.reading() as reader:
        require_ready(app, reader, request, approval=approval, consent=None, checks={})


@pytest.mark.parametrize("result", ["missing", "refused", "crash", "invalid", "allow"])
def test_only_a_checked_commit_notifies(app: AppState, result: str) -> None:
    request = _install(app)
    seen: list[Change] = []
    notices: list[Change] = []
    transactions: list[Tx] = []

    def notify(change: Change) -> None:
        if transactions[-1].ended and app.db.query_one("SELECT * FROM p_demo_log") is not None:
            notices.append(change)

    def check(change: Change) -> bool:
        assert not transactions[-1].ended
        assert transactions[-1].query_one("SELECT * FROM p_demo_log") is not None
        seen.append(change)
        if result == "refused":
            raise Refusal("private detail")
        if result == "crash":
            raise ValueError("private detail")
        return result == "allow"

    def run() -> None:
        app.services["plugins"].get("demo").permission_policy = PluginPolicy(
            request.plugin,
            request.permissions,
            {} if result == "missing" else {KEY: check},
            {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
            notify=notify,
        )
        with checked_write(app, MEMBER, "pr_1", "demo", action=RULE.action, status="review") as tx:
            transactions.append(tx)
            assert not notices
            tx.execute("INSERT INTO p_demo_log VALUES ('proposed')")

    if result == "allow":
        run()
        assert notices == seen and len(seen) == 1
        assert app.db.query_one("SELECT * FROM p_demo_log") is not None
    else:
        with pytest.raises(ApiError, match="Plugin demo") as refused:
            run()
        assert "private detail" not in str(refused.value)
        assert len(seen) == (0 if result == "missing" else 1)
        assert not notices and app.db.query_one("SELECT * FROM p_demo_log") is None


def test_a_grant_never_replaces_project_rights_or_the_switch(app: AppState) -> None:
    request = _install(app)
    cases: tuple[tuple[Principal, AccessRequest, Status, str], ...] = (
        (MEMBER, replace(request, project_id="pr_2"), "review", "needs permission in this project"),
        (replace(MEMBER, role="admin"), request, "review", "Current project access"),
        (MEMBER, request, "planned", "demo did not declare"),
        (MEMBER, request, "review", "demo is unavailable"),
    )
    for actor, req, status, message in cases:
        if actor is MEMBER and status == "review" and req is request:
            with app.db.write() as conn:
                conn.execute("UPDATE project_plugins SET enabled=0 WHERE project_id='pr_1'")
        app.services["plugins"].get("demo").permission_policy = PluginPolicy(
            req.plugin,
            req.permissions,
            {KEY: lambda _: True},
            {req.project_id: (Approval(app, ADMIN, req), GuardConsent(app, OWNER, req))},
        )
        with (
            pytest.raises(ApiError, match=message),
            checked_write(app, actor, req.project_id, "demo", action=RULE.action, status=status),
        ):
            pytest.fail("No write should be reached")


def test_unknown_or_installation_actions_and_ambiguous_checks_are_refused() -> None:
    for name in ("plugin.switch", "unknown.change"):
        with pytest.raises(ValueError, match="project action"):
            Permission(name)
    with pytest.raises(ValueError, match="required guard"):
        replace(RULE, guards=frozenset())
    with pytest.raises(ValueError, match="two guard policies"):
        AccessRequest(
            "pr_1", ReviewedManifest.of(_manifest()), (RULE, replace(RULE, required=frozenset()))
        )


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("inactive", "Current project access"),
        ("owner changed", "Only the owner"),
        ("changed plugin", "demo needs a current review"),
        ("unloaded", "demo needs a current review"),
        ("archived", "project is archived"),
    ],
)
def test_a_stale_approval_cannot_admit_a_write(app: AppState, reason: str, message: str) -> None:
    request = _install(app)
    approval = Approval(app, ADMIN, request)
    consent = GuardConsent(app, OWNER, request)
    if reason == "inactive":
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    elif reason == "owner changed":
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    elif reason == "changed plugin":
        # The approved request covers fewer commands. The installed snapshot still asks for all.
        request = replace(request, plugin=replace(request.plugin, commands=()))
    elif reason == "unloaded":
        loader_state.forget(app.services["plugins"].get("demo").context)
    else:
        with app.db.write() as conn:
            conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_1'")
    app.services["plugins"].get("demo").permission_policy = PluginPolicy(
        request.plugin, request.permissions, {KEY: lambda _: True}, {"pr_1": (approval, consent)}
    )
    with (
        pytest.raises(ApiError, match=message),
        checked_write(app, MEMBER, "pr_1", "demo", action=RULE.action, status="review"),
    ):
        pytest.fail("A stale decision was accepted")


def _switch(
    app: AppState,
    route: str,
    enabled: bool,
    revision: int,
    principal: Principal = ADMIN,
    slug: str = "alpha",
    plugin: str = "demo",
    listens: bool = False,
) -> None:
    if route == "plugins":
        body = PluginSwitchRequest(enabled=enabled, revision=revision, listens=listens)
        plugins.switch_plugin(app, slug, plugin, body, principal)
    else:
        request = PutFeatureStateRequest(enabled=enabled, revision=revision, listens=listens)
        feature_catalogue._switch_and_read(app, slug, plugin, request, principal)


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_enablement_checks_the_installed_policy_on_both_routes(app: AppState, route: str) -> None:
    request = _install(app)
    item = app.services["plugins"].get("demo")
    approval = Approval(app, ADMIN, request)
    consent = GuardConsent(app, OWNER, request)
    pending = PluginPolicy(
        request.plugin, request.permissions, {KEY: lambda _: True}, {"pr_1": (approval, None)}
    )
    _switch(app, route, False, 1)
    item.permission_policy = pending
    with pytest.raises(ApiError, match="demo needs owner opt-in"):
        _switch(app, route, True, 2)
    approved = replace(pending, decisions={"pr_1": (approval, consent)})
    item.permission_policy = replace(approved, permissions=(RULE, Permission("ticket.create")))
    with pytest.raises(ApiError, match="demo needs admin approval"):
        _switch(app, route, True, 2)
    item.permission_policy = approved
    with pytest.raises(ApiError, match="demo needs admin approval"):
        _switch(app, route, True, 1, slug="beta")
    with pytest.raises(ApiError, match="signed-in"):
        _switch(app, route, True, 2, replace(ADMIN, kind="agent", via="key", key_scope="admin"))
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    _switch(app, route, True, 2)
    assert state_of(app.db, "pr_1", "demo") == (True, 3)
    assert state_of(app.db, "pr_2", "demo") == (True, 1)


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize("result", ["refused", "false", "crash", "missing", "allow"])
def test_a_plugin_can_refuse_its_own_switch_off_but_a_bug_cannot_trap_it(
    app: AppState, route: str, result: str, caplog: pytest.LogCaptureFixture
) -> None:
    request = replace(_install(app), permissions=(), before_disable="working")
    calls: list[Change] = []

    def check(change: Change) -> bool:
        calls.append(change)
        if result == "refused":
            raise Refusal("private detail")
        if result == "crash":
            raise RuntimeError("private detail")
        return result == "allow"

    app.services["plugins"].get("demo").permission_policy = PluginPolicy(
        request.plugin,
        (),
        {} if result == "missing" else {("demo", "working"): check},
        {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
        before_disable="working",
    )
    with pytest.raises(ApiError, match="switched by someone else"):
        _switch(app, route, False, 0)
    assert not calls
    if result in {"refused", "false", "missing"}:
        with pytest.raises(ApiError, match="Plugin demo") as refusal:
            _switch(app, route, False, 1)
        assert "private detail" not in str(refusal.value)
        assert state_of(app.db, "pr_1", "demo") == (True, 1)
    else:
        _switch(app, route, False, 1)
        assert state_of(app.db, "pr_1", "demo") == (False, 2)
    assert ("Plugin demo check crashed" in caplog.text) == (result == "crash")
    assert "private detail" not in caplog.text
    assert calls == (
        [] if result == "missing" else [Change("demo", "stable", "pr_1", "plugin.switch", None)]
    )


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_intake_never_inherits_a_switch_without_explicit_opt_in(app: AppState, route: str) -> None:
    _intake(app, reserved=True)
    with pytest.raises(ApiError, match="intake needs"):
        _switch(app, route, True, 0, plugin="intake")
    assert state_of(app.db, "pr_1", "intake") == (False, 0)


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_an_approval_does_not_put_a_plugin_of_somebody_else_on(
    app: AppState, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """It asks for project access, which only counts with the roles on, and then it is refused as
    any other one: as it is now, such a plugin cannot be switched on at all."""
    request = _install(app)
    monkeypatch.setattr(fit, "OURS", fit.OURS - {"demo"})
    _switch(app, route, False, 1)
    app.services["plugins"].get("demo").permission_policy = PluginPolicy(
        request.plugin,
        request.permissions,
        {KEY: lambda _: True},
        {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
    )
    with pytest.raises(
        ApiError, match="A plugin that does not come with crewhub cannot be switched on"
    ):
        _switch(app, route, True, 2)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    with app.db.write() as conn:
        conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    with pytest.raises(ApiError, match="needs active project access"):
        _switch(app, route, True, 2)


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_a_human_admin_key_can_switch_but_never_approve(app: AppState, route: str) -> None:
    request = _install(app)
    person = replace(ADMIN, via="key")
    _switch(app, route, False, 1, person)
    _switch(app, route, True, 2, person)
    assert state_of(app.db, "pr_1", "demo") == (True, 3)
    with pytest.raises(ApiError, match="session"):
        Approval(app, person, request)
    with pytest.raises(ApiError, match="session"):
        GuardConsent(app, replace(OWNER, via="key"), request)


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize(
    "reason", ["discarded", "former admin", "owner changed", "inactive", "unrelated"]
)
def test_a_stale_policy_cannot_run_or_trap_switch_off(
    app: AppState, route: str, reason: str
) -> None:
    request = replace(_install(app), before_disable="working")
    item = app.services["plugins"].get("demo")
    calls: list[Change] = []

    def check(change: Change) -> bool:
        calls.append(change)
        return True

    item.permission_policy = PluginPolicy(
        request.plugin,
        request.permissions,
        {("demo", "working"): check},
        {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
        before_disable="working",
    )
    if reason == "discarded":
        loader_state.forget(item.context)
    elif reason == "former admin":
        with app.db.write() as conn:
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='kim'")
    elif reason == "owner changed":
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    elif reason == "inactive":
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    with pytest.raises(ApiError, match="Admin only"):
        _switch(app, route, False, 1, MEMBER)
    _switch(app, route, False, 1, OWNER)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    assert len(calls) == (1 if reason == "unrelated" else 0)


def test_an_unauthorized_writer_cannot_see_plugin_availability(app: AppState) -> None:
    _install(app)
    with (
        pytest.raises(ApiError, match="needs permission in this project"),
        checked_write(app, MEMBER, "pr_2", "unknown", action=RULE.action, status="review"),
    ):
        pytest.fail("A missing project right admitted a write")


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize("reason", ["discarded", "former admin", "owner changed", "inactive"])
def test_a_missing_guard_blocks_only_while_authorized(
    app: AppState, route: str, reason: str
) -> None:
    request = replace(_install(app), permissions=(), before_disable="working")
    item = app.services["plugins"].get("demo")
    item.permission_policy = PluginPolicy(
        request.plugin,
        (),
        {},
        {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
        before_disable="working",
    )
    with pytest.raises(ApiError, match="switched by someone else"):
        _switch(app, route, False, 0, OWNER)
    with pytest.raises(ApiError, match="Plugin demo is missing a check"):
        _switch(app, route, False, 1, OWNER)
    assert state_of(app.db, "pr_1", "demo") == (True, 1)
    if reason == "discarded":
        loader_state.forget(item.context)
    elif reason == "former admin":
        with app.db.write() as conn:
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='kim'")
    elif reason == "owner changed":
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    else:
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    _switch(app, route, False, 1, OWNER)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize("enabled", [False, True])
def test_an_absent_plugin_has_no_switch(app: AppState, route: str, enabled: bool) -> None:
    _install(app)
    with pytest.raises(ApiError) as missing:
        _switch(app, route, enabled, 0, plugin="absent")
    assert missing.value.code == "not_found"
    assert state_of(app.db, "pr_1", "absent") == (False, 0)


def test_a_body_error_rolls_back_and_a_notification_error_cannot_undo_a_commit(
    app: AppState, caplog: pytest.LogCaptureFixture
) -> None:
    request = _install(app)
    checks: list[Change] = []
    notices: list[Change] = []

    def check(change: Change) -> bool:
        checks.append(change)
        return True

    def notify(change: Change) -> None:
        notices.append(change)
        raise RuntimeError("private notice")

    app.services["plugins"].get("demo").permission_policy = PluginPolicy(
        request.plugin,
        request.permissions,
        {KEY: check},
        {"pr_1": (Approval(app, ADMIN, request), GuardConsent(app, OWNER, request))},
        notify=notify,
    )
    with (
        pytest.raises(RuntimeError, match="cancelled"),
        checked_write(app, MEMBER, "pr_1", "demo", action=RULE.action, status="review") as tx,
    ):
        tx.execute("INSERT INTO p_demo_log VALUES ('aborted')")
        raise RuntimeError("cancelled")
    assert not checks and not notices and not app.db.query("SELECT * FROM p_demo_log")
    with checked_write(app, MEMBER, "pr_1", "demo", action=RULE.action, status="review") as tx:
        tx.execute("INSERT INTO p_demo_log VALUES ('saved')")
    assert checks == notices and len(notices) == 1
    assert [r[0] for r in app.db.query("SELECT value FROM p_demo_log")] == ["saved"]
    assert "Plugin demo notification failed" in caplog.text
    assert "private notice" not in caplog.text


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_a_third_party_plugin_named_intake_keeps_its_switch(app: AppState, route: str) -> None:
    from crewhub_loops.plugins.loader import _switched_on

    _intake(app, reserved=False)
    _switch(app, route, True, 0, plugin="intake")
    assert _switched_on(app, "pr_1", "intake")
    _switch(app, route, False, 1, plugin="intake")
    assert state_of(app.db, "pr_1", "intake") == (False, 2)
