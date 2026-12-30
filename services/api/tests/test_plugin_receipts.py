"""A reviewed plugin keeps only the authority two distinct human decisions allow."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import Channel, PluginDecision, PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, plugin_receipts
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change, checked_write
from crewhub_loops.domain.plugins import state_of
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Registration
from crewhub_loops.hooks.errors import Refusal
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.plugins.click import Click
from crewhub_loops.plugins.errors import CoreRefusal, PluginError
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.settings import Settings
from sdk2_context import clicked
from test_hook_commands import dispatcher, unit
from test_plugin_permissions import ADMIN, MEMBER, OWNER, _install, _switch
from test_plugin_permissions import app as app


def declared(
    *,
    channel: Channel = "stable",
    guard: bool = True,
    extra: bool = False,
    listens: bool = False,
) -> PluginManifest:
    rules = [
        {
            "action": "comment.create",
            "status": "review",
            "guards": ["classify"] if guard else [],
            "required": ["classify"] if guard else [],
        }
    ]
    if extra:
        rules.append({"action": "ticket.create"})
    return PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": "1.0.0",
            "channel": channel,
            "requires": {"hooks": ">=2.0.0"},
            "access": {
                "permissions": rules,
                "beforeDisable": "busy" if guard else None,
            },
            **({"listens": True} if listens else {}),
        }
    )


def mount(
    app: AppState,
    manifest: PluginManifest,
    *,
    check: Callable[[Change], bool] | None = lambda _: True,
    off: Callable[[Change], bool] | None = lambda _: True,
    trusted: bool = True,
) -> AccessRequest:
    """Run the actual SDK registration, freeze and mount with in-memory dependencies."""
    item = Installed(manifest, Path())
    registry = PluginRegistry({"demo": item}, enablement_graph=Graph({"demo": manifest}))
    ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
    module = ModuleType("demo")

    def register(context: Sdk2Context) -> None:
        if manifest.access and manifest.access.guards:
            if check:
                context.hooks.guard("classify", check)
            if off:
                context.hooks.guard("busy", off)

    module.__dict__["register"] = register
    hook_load.collect(manifest, module, ctx, 0)
    loader._mount_sdk2(FastAPI(), registry, manifest, ctx)
    if trusted:
        item.guard_owner = ctx
        item.guard_dispatch = lambda callback, change: callback(change)
    app.services["plugins"] = registry
    reviewed = item.current_review()
    assert reviewed is not None
    return AccessRequest.declared("pr_1", reviewed)


def approve(app: AppState, proposal: AccessRequest, current: int = 0) -> int:
    return plugin_receipts.record(
        app, ADMIN, proposal, decision="approve", expected_revision=current
    )


def opt_in(app: AppState, proposal: AccessRequest, current: int = 1) -> int:
    return plugin_receipts.record(
        app, OWNER, proposal, decision="opt_in", expected_revision=current
    )


def _blocked_route(
    app: AppState,
    message: str = (
        "Access to the Demo plugin for this project was revoked or has not yet been approved."
    ),
) -> None:
    guard = loader._enforced("demo", "Demo").dependency
    assert guard is not None
    request = SimpleNamespace(
        path_params={"slug": "alpha"}, app=SimpleNamespace(state=SimpleNamespace(chl=app))
    )
    now = Click()
    with pytest.raises(ApiError) as denied:
        guard(request, ADMIN, now)
    assert (denied.value.status, denied.value.code) == (409, "plugin_off")
    assert (now.who, now.plugin) == (None, None)  # refused: no click was made of it
    assert denied.value.message == message
    assert denied.value.detail is None
    assert state_of(app.db, "pr_1", "demo") == (True, 1)


def test_an_existing_on_switch_has_no_implicit_access_or_consent(app: AppState) -> None:
    _install(app)
    proposal = mount(app, declared())
    assert state_of(app.db, "pr_1", "demo") == (True, 1)
    assert not loader._switched_on(app, "pr_1", "demo")
    _blocked_route(app)
    with pytest.raises(ApiError, match="admin approval"):
        opt_in(app, proposal, 0)
    for actor in (
        MEMBER,
        replace(MEMBER, role="admin"),
        replace(ADMIN, via="key"),
        replace(OWNER, bound_user="ada"),
    ):
        with pytest.raises(ApiError):
            plugin_receipts.record(app, actor, proposal, decision="approve", expected_revision=0)
    assert not app.db.query("SELECT revision FROM plugin_permission_receipts")
    assert approve(app, proposal) == 1
    with pytest.raises(ApiError, match="owner"):
        plugin_receipts.record(app, ADMIN, proposal, decision="opt_in", expected_revision=1)
    with pytest.raises(ApiError, match="owner opt-in"):
        _switch(app, "features", True, 1)
    assert not loader._switched_on(app, "pr_1", "demo")
    assert opt_in(app, proposal) == 2
    assert loader._switched_on(app, "pr_1", "demo")
    assert not loader._switched_on(app, "pr_2", "demo")
    with pytest.raises(ApiError, match="decision changed"):
        opt_in(app, proposal)
    assert state_of(app.db, "pr_1", "demo") == (True, 1)


def test_reloading_reuses_narrower_scope_but_never_a_revoked_decision(app: AppState) -> None:
    _install(app)
    original = mount(app, declared(extra=True))
    approve(app, original)
    opt_in(app, original)
    restarted = AppState(app.settings, app.db, app.bus)
    narrow = mount(restarted, declared())
    assert loader._switched_on(restarted, "pr_1", "demo")
    with pytest.raises(ApiError, match="current review"):
        approve(restarted, original, 2)
    assert (
        plugin_receipts.record(restarted, OWNER, narrow, decision="withdraw", expected_revision=2)
        == 3
    )
    assert not loader._switched_on(restarted, "pr_1", "demo")
    with (
        pytest.raises(ApiError, match="owner opt-in"),
        checked_write(restarted, MEMBER, "pr_1", "demo", action="comment.create", status="review"),
    ):
        pytest.fail("A withdrawn opt-in admitted a write")
    assert opt_in(restarted, narrow, 3) == 4
    assert loader._switched_on(restarted, "pr_1", "demo")
    assert (
        plugin_receipts.record(restarted, ADMIN, narrow, decision="revoke", expected_revision=4)
        == 5
    )
    assert not loader._switched_on(restarted, "pr_1", "demo")
    _check_dropped_access_timer(restarted)
    mount(restarted, declared())
    _blocked_route(restarted)
    assert approve(restarted, narrow, 5) == 6
    assert not loader._switched_on(restarted, "pr_1", "demo")
    assert opt_in(restarted, narrow, 6) == 7
    mount(restarted, declared(extra=True))
    assert not loader._switched_on(restarted, "pr_1", "demo")
    mount(restarted, declared(channel="beta"))
    assert not loader._switched_on(restarted, "pr_1", "demo")
    item = restarted.services["plugins"].get("demo")
    item.permission_policy = None
    item.manifest.access = None
    assert not loader._switched_on(restarted, "pr_1", "demo")
    with pytest.raises(ApiError, match="demo is missing"):
        _switch(restarted, "plugins", True, 1)
    assert state_of(restarted.db, "pr_1", "demo") == (True, 1)


def _check_dropped_access_timer(app: AppState) -> None:
    """A channel change without access cannot revive a revoked project via a timer."""
    manifest = PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": "2.0.0",
            "channel": "beta",
            "requires": {"hooks": ">=2.1.0"},
            "commands": ["comment.create", "host_task.ask"],
            "hostTasks": ["git.gh.prs"],
        }
    )
    registry = PluginRegistry(
        {"demo": Installed(manifest, Path())}, enablement_graph=Graph({"demo": manifest})
    )
    ctx = Sdk2Context(
        manifest,
        app.db,
        app.bus,
        APIRouter(),
        lambda _: None,
        may_use=lambda project: loader._switched_on(app, project, "demo"),
    )
    module = ModuleType("demo")
    with app.db.write() as conn:
        for i in (1, 2):
            conn.execute(
                "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
                " created_at, updated_at, status_changed_at)"
                " VALUES (?, ?, ?, 1, 'Timer', 'task', 'planned', 'ada', 't', 't', 't')",
                (f"tk_{i:012}", "AL-1" if i == 1 else "BE-1", f"pr_{i}"),
            )

    def tick() -> None:
        assert [p.id for p in ctx.enabled_projects(1)] == ["pr_2"]
        assert [p.id for p in ctx.enabled_projects(-1)] == ["pr_2"]
        assert ctx.enabled_by("pr_1") is None
        assert ctx.enabled_by("pr_2") == "ada"
        invalid: list[Any] = [None, 42, b"pr_2", ["pr_2"], {"id": "pr_2"}]
        for project in invalid:
            assert ctx.enabled_by(project) is None
        with pytest.raises(CoreRefusal, match="project access") as comment:
            with clicked("demo", "ada"):
                ctx.comment("AL-1", actor_id="ada", text="blocked")
        with patch("crewhub_loops.domain.host_tasks.sweep") as sweep:
            with pytest.raises(PluginError, match="project access") as task:
                ctx.host_task("git.gh.prs", {}, asked_by=ADMIN)
            with pytest.raises(PluginError, match="project access") as result:
                ctx.host_task_result("task")
            sweep.assert_not_called()
        for refusal in (comment.value, task.value, result.value):
            assert isinstance(refusal, ApiError)
            assert (refusal.status, refusal.code, refusal.detail) == (403, "forbidden", None)
            assert refusal.message == (
                "A plugin with prior project access cannot post an unscoped comment."
                if refusal is comment.value
                else "A plugin with prior project access cannot request unscoped host tasks"
                " or read their results."
            )
        with clicked("demo", "ada", "pr_2"):
            ctx.comment("BE-1", actor_id="ada", text="allowed")

    module.__dict__["register"] = lambda context: context.every(120, tick)
    hook_load.collect(manifest, module, ctx, 0)
    loader._mount_sdk2(FastAPI(), registry, manifest, ctx)
    app.services["plugins"] = registry
    assert not loader._switched_on(app, "pr_1", "demo")
    assert loader._switched_on(app, "pr_2", "demo")
    ((_, callback),) = ctx.timers
    callback()
    _blocked_route(
        app,
        "This version of the Demo plugin no longer declares project access."
        " Ask an admin to restore a version that does.",
    )
    assert [row["ticket_id"] for row in app.db.query("SELECT ticket_id FROM comments")] == [
        "tk_000000000002"
    ]
    commands = dispatcher(Registration("demo", commands=("comment.create",)))
    with write_tx(app.db, None) as tx:
        run = unit(commands, tx, "demo")
        with pytest.raises(ApiError, match="project access"):
            run.commands("demo", ADMIN, "pr_1").execute(
                "comment.create", ref="AL-1", text="blocked"
            )
    assert app.db.query("SELECT id FROM host_tasks") == []


def test_guardless_declaration_needs_only_an_admin_and_the_boundary_remains_off(
    app: AppState,
) -> None:
    _install(app)
    manifest = declared(channel="nightly", guard=False)
    manifest.requires.features["releases"] = ">=1.0.0"
    proposal = mount(app, manifest)
    approve(app, proposal)
    _blocked_route(
        app, "A feature required by the Demo plugin is off or unavailable in this project."
    )
    features.set_feature(app.db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    assert loader._switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="no refusing"):
        opt_in(app, proposal)
    _switch(app, "plugins", True, 1)
    with checked_write(app, MEMBER, "pr_1", "demo", action="comment.create", status="review") as tx:
        tx.execute("INSERT INTO p_demo_log VALUES ('allowed')")
    assert loader._switched_on(app, "pr_1", "demo")
    with app.db.write() as conn:
        conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    assert not loader._switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="active project access"):
        _switch(app, "features", True, 2)
    with pytest.raises(ApiError, match="active project access"):
        approve(app, proposal, 1)
    assert state_of(app.db, "pr_1", "demo") == (True, 2)
    assert plugin_receipts.record(app, ADMIN, proposal, decision="revoke", expected_revision=1) == 2


def test_recovery_requires_current_humans_and_the_actual_off_guard(app: AppState) -> None:
    _install(app)
    request = mount(app, declared(), off=None)
    approve(app, request)
    opt_in(app, request)
    with pytest.raises(ApiError, match="demo is missing"):
        _switch(app, "features", False, 1)
    mount(app, declared())
    with app.db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='kim'")
    with pytest.raises(ApiError, match="Admin only"):
        _switch(app, "features", True, 1, OWNER)
    _switch(app, "features", False, 1, OWNER)
    plugin_receipts.record(app, OWNER, request, decision="approve", expected_revision=2)
    with pytest.raises(ApiError, match="owner opt-in"):
        _switch(app, "features", True, 2, OWNER)
    opt_in(app, request, 3)
    _switch(app, "features", True, 2, OWNER)

    def refuse(_: Change) -> bool:
        raise Refusal("still active")

    mount(app, declared(guard=False))
    with pytest.raises(ApiError, match="demo is missing its switch-off check"):
        _switch(app, "features", False, 3, OWNER)
    mount(app, declared(), off=refuse, check=None)
    with pytest.raises(ApiError, match="demo refused"):
        _switch(app, "features", False, 3, OWNER)
    mount(app, declared(), check=None)
    _switch(app, "plugins", False, 3, OWNER)
    assert state_of(app.db, "pr_1", "demo") == (False, 4)


def test_a_replacement_owner_opts_in_separately_and_no_event_can_be_overwritten(
    app: AppState,
) -> None:
    _install(app)
    proposal = mount(app, declared())
    approve(app, proposal)
    opt_in(app, proposal)
    app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    assert not loader._switched_on(app, "pr_1", "demo")
    assert plugin_receipts.record(app, ADMIN, proposal, decision="opt_in", expected_revision=2) == 3
    assert loader._switched_on(app, "pr_1", "demo")
    for sql in (
        "UPDATE plugin_permission_receipts SET actor_id='ada'",
        "DELETE FROM plugin_permission_receipts",
        "INSERT OR REPLACE INTO plugin_permission_receipts SELECT * FROM plugin_permission_receipts WHERE revision=1",
        "INSERT INTO plugin_permission_receipts VALUES ('pr_1','demo:stable:5','demo','stable',5,'revoke','ada','t',NULL)",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="plugin_receipt"), app.db.write() as conn:
            conn.execute(sql)
    assert [
        row[0]
        for row in app.db.query("SELECT revision FROM plugin_permission_receipts ORDER BY revision")
    ] == [1, 2, 3]


def test_permissions_and_handlers_are_frozen_at_registration(app: AppState) -> None:
    _install(app)
    manifest = declared()
    proposal = mount(app, manifest)
    original = app.services["plugins"].get("demo")
    manifest.access = None
    assert proposal.guard_names == {"busy", "classify"}
    with pytest.raises(PluginError):
        original.context.hooks.guard("busy", lambda _: True)
    with pytest.raises(ValidationError):
        declared().model_validate(
            {
                "id": "demo",
                "title": "Demo",
                "version": "1.0.0",
                "sdk": 2,
                "access": {"permissions": [{"action": "ticket.create", "required": ["missing"]}]},
            }
        )
    with pytest.raises(ValidationError):
        declared().model_validate(
            {
                "id": "demo",
                "title": "Demo",
                "version": "1.0.0",
                "sdk": 2,
                "access": {"permissions": [{"action": "ticket.create", "unknown": True}]},
            }
        )
    assert not proposal.covers(replace(proposal, plugin=replace(proposal.plugin, hooks_range=None)))


def test_an_ordinary_plugin_never_inherits_a_veto_from_its_name_or_prior_receipts(
    app: AppState,
) -> None:
    _install(app)
    original = mount(app, declared())
    approve(app, original)
    opt_in(app, original)
    calls: list[Change] = []

    def refuse(change: Change) -> bool:
        calls.append(change)
        return False

    ordinary = mount(app, declared(), trusted=False, off=refuse)
    assert original == ordinary
    assert not loader._switched_on(app, "pr_1", "demo")
    with pytest.raises(ApiError, match="demo cannot register a veto"):
        approve(app, ordinary, 2)
    with pytest.raises(ApiError, match="demo cannot register a veto"):
        _switch(app, "plugins", True, 1)
    _switch(app, "features", False, 1)
    assert not calls and state_of(app.db, "pr_1", "demo") == (False, 2)


def test_restoring_the_project_restores_only_the_recorded_review(app: AppState) -> None:
    _install(app)
    original = mount(app, declared())
    approve(app, original)
    opt_in(app, original)
    with closing(Database(":memory:")) as fresh:
        with (
            app.db.exclusive("copy decisions") as source,
            fresh.exclusive("restore decisions") as dest,
        ):
            source.backup(dest)
        new = AppState(app.settings, fresh, Bus())
        restored = mount(new, declared())
        assert loader._switched_on(new, "pr_1", "demo")
        assert not loader._switched_on(new, "pr_2", "demo")
        assert (
            plugin_receipts.record(new, ADMIN, restored, decision="revoke", expected_revision=2)
            == 3
        )
        assert not loader._switched_on(new, "pr_1", "demo")
        assert loader._switched_on(app, "pr_1", "demo")


def test_a_declaration_cannot_borrow_legacy_command_authority(app: AppState) -> None:
    request = mount(app, declared())
    for change in (
        replace(request.plugin, commands=("comment.create",)),
        replace(request.plugin, host_tasks=("new.task",)),
    ):
        with pytest.raises(ValueError, match="legacy commands"):
            AccessRequest.declared("pr_1", change)


@pytest.mark.parametrize("route", ["plugins", "features"])
@pytest.mark.parametrize("removed", [False, True])
@pytest.mark.parametrize(
    "reason", ["revoke", "withdraw", "admin disabled", "owner left", "inactive"]
)
def test_a_missing_off_guard_requires_two_live_decisions(
    app: AppState,
    route: str,
    removed: bool,
    reason: str,
) -> None:
    _install(app)
    request = mount(app, declared(), off=None)
    approve(app, request)
    opt_in(app, request)
    if removed:
        mount(app, declared(guard=False))
    with pytest.raises(ApiError, match="Plugin demo is missing"):
        _switch(app, route, False, 1, OWNER)
    if reason == "revoke":
        plugin_receipts.record(app, ADMIN, request, decision="revoke", expected_revision=2)
    elif reason == "withdraw":
        plugin_receipts.record(app, OWNER, request, decision="withdraw", expected_revision=2)
    elif reason == "admin disabled":
        with app.db.write() as conn:
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='kim'")
    elif reason == "owner left":
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    else:
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    _switch(app, route, False, 1, OWNER)
    assert state_of(app.db, "pr_1", "demo") == (False, 2)


@pytest.mark.parametrize("decision", ["approve", "revoke", "withdraw"])
def test_a_retired_snapshot_never_prevents_recovery(
    app: AppState, decision: PluginDecision
) -> None:
    _install(app)
    request = mount(app, declared())
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO plugin_permission_receipts VALUES"
            " ('pr_1','demo:stable:1','demo','stable',1,'approve','ada','t','{}')"
        )
    assert not loader._switched_on(app, "pr_1", "demo")
    _switch(app, "features", False, 1)
    assert plugin_receipts.record(app, OWNER, request, decision=decision, expected_revision=1) == 2
    assert plugin_receipts.revision_of(app.db, "pr_1", "demo", "stable") == 2


@pytest.mark.parametrize("helper", ["hooks", "timers", "switches"])
def test_project_access_cannot_use_unscoped_dispatch(app: AppState, helper: str) -> None:
    manifest = declared()
    ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
    module = ModuleType("demo")

    def register(context: Sdk2Context) -> None:
        if helper == "hooks":
            context.hooks.register(lambda: None)
        if helper == "timers":
            context.timers.append((120, lambda: None))

    module.__dict__["register"] = register
    if helper == "switches":
        hook_load.collect(manifest, module, ctx, 0)
        with pytest.raises(PluginError, match="unscoped switch list"):
            ctx.enabled_projects(1)
        with pytest.raises(PluginError, match="unscoped switch reader"):
            ctx.enabled_by("pr_1")
        invalid: Any = []
        with pytest.raises(PluginError, match="unscoped switch reader"):
            ctx.enabled_by(invalid)
    else:
        with pytest.raises(PluginError, match="unscoped hooks or timers"):
            hook_load.collect(manifest, module, ctx, 0)


@pytest.mark.parametrize("helper", ["hosts", "secrets", "installation"])
def test_a_project_approval_cannot_grant_installation_helpers(app: AppState, helper: str) -> None:
    request = mount(app, declared(guard=False))
    plugin = request.plugin
    changed = {
        "hosts": replace(plugin, hosts=("local",)),
        "secrets": replace(plugin, secrets=("setting",)),
        "installation": replace(plugin, installation_wide=("/info",)),
    }
    with pytest.raises(ValueError, match="installation-wide"):
        AccessRequest.declared(request.project_id, changed[helper])
