"""Private Intake operation checks with an in-memory implementation and host."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest
from fastapi import APIRouter, FastAPI

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, intake_reopened, intake_store, plugin_receipts, plugins
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.intake_history import Scope
from crewhub_loops.domain.intake_lead import Lead, Prompts, Run
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_host import IntakeHost, OwnerNotice
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins import bundled, hook_load, intake_guard, loader
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.settings import Settings
from test_intake_lead import COPY, LEAD
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER, prepare_intake
from test_plugin_permissions import _switch


@pytest.fixture
def app(project_db: Database) -> AppState:
    prepare_intake(project_db, switched=False)
    state = AppState(Settings.model_construct(owner_user_id=ADMIN.id), project_db, Bus())
    store = Mock(spec=SecretStore)
    store.status.return_value = []
    state.services["plugin_secrets"] = store
    return state


def change_roles(tx: Tx, who: str, *roles: str) -> None:
    """End what somebody holds here and give these, in one new revision."""
    row = tx.query_one("SELECT max(revision) + 1 AS n FROM project_access_revisions")
    assert row is not None
    tx.execute(
        "INSERT INTO project_access_revisions"
        " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
        " VALUES ('pr_1',?,?,'save','ada','t')",
        (row["n"], f"op-{row['n']}"),
    )
    tx.execute(
        "UPDATE project_roles SET to_rev=? WHERE principal_id=? AND to_rev IS NULL", (row["n"], who)
    )
    for role in roles:
        tx.execute(
            "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',?,NULL)", (who, role, row["n"])
        )


def bind(
    app: AppState,
    check: Callable[[Change], object] = lambda _: True,
    *,
    additional: tuple[str, ...] = (),
    ours: PluginManifest | None = None,
) -> tuple[IntakeHost, AccessRequest]:
    rules = [
        {"action": f"intake.{name}"}
        for name in ("submit", "lead_delivery", "classify", "ask", "note", "escalate")
    ]
    rules.extend({"action": f"intake.{name}"} for name in additional)
    rules.extend(
        ({"action": "intake.admit", "status": "planned"}, {"action": "intake.requester_view"})
    )
    manifest = ours or PluginManifest.model_validate(
        {
            "id": "intake",
            "title": "Intake",
            "sdk": 2,
            "version": "1.0.0",
            "requires": {"hooks": ">=2.0.0"},
            "access": {
                "permissions": [
                    {**rule, "guards": ["validate"], "required": ["validate"]} for rule in rules
                ]
                + [{"action": "intake.reply", "guards": ["validate"]}]
            },
        }
    )
    item = Installed(manifest, Path())
    registry = PluginRegistry({"intake": item}, enablement_graph=Graph({"intake": manifest}))
    ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
    module = ModuleType("intake")
    module.__dict__["register"] = lambda context: context.hooks.guard("validate", check)
    hook_load.collect(manifest, module, ctx, 0)
    loader._mount_sdk2(FastAPI(), registry, manifest, ctx)
    item.guard_owner = ctx
    item.guard_dispatch = lambda callback, change: callback(change)
    app.services["plugins"] = registry
    reviewed = item.current_review()
    assert reviewed is not None
    return IntakeHost(app, ctx), AccessRequest.declared(PROJECT, reviewed)


def mount(
    app: AppState,
    check: Callable[[Change], object] = lambda _: True,
    *,
    additional: tuple[str, ...] = (),
    ours: PluginManifest | None = None,
) -> tuple[IntakeHost, AccessRequest]:
    host, request = bind(app, check, additional=additional, ours=ours)
    switch_on(app, request)
    return host, request


def switch_on(app: AppState, request: AccessRequest) -> None:
    plugin_receipts.record(app, ADMIN, request, decision="approve", expected_revision=0)
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=1)
    _switch(app, "plugins", True, 0, ADMIN, plugin="intake")


@pytest.mark.parametrize("roles", ["off", "never set"])
@pytest.mark.parametrize("route", ["plugins", "features"])
def test_intake_stays_off_while_the_roles_are_not_in_force(
    app: AppState, route: str, roles: str
) -> None:
    """Also with every approval on record."""
    _, request = bind(app, lambda _: True)
    plugin_receipts.record(app, ADMIN, request, decision="approve", expected_revision=0)
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=1)
    with app.db.write() as conn:
        if roles == "off":
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
        else:
            conn.execute("DELETE FROM global_features WHERE key='roles_enforced'")
    with pytest.raises(ApiError) as refused:
        _switch(app, route, True, 0, ADMIN, plugin="intake")
    assert refused.value.message == "Plugin intake needs active project access"
    assert plugins.state_of(app.db, "pr_1", "intake") == (False, 0)
    with app.db.write() as conn:  # the same switch works once they are: nothing else stopped it
        conn.execute(
            "INSERT OR REPLACE INTO global_features VALUES ('roles_enforced','true',1,'t','ada')"
        )
    _switch(app, route, True, 0, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, "pr_1", "intake") == (True, 1)


def test_bound_lead_and_human_share_one_status_scoped_policy(app: AppState) -> None:
    seen: list[Change] = []

    def track(change: Change) -> bool:
        seen.append(change)
        return True

    host, request = mount(app, track)
    assert intake_guard.startup(app.db, bundled.program_plugins_dir()) == "off"
    host, _ = bind(app, track)
    run = Run(Scope(PROJECT, "r1", 1, 0, 0), LEAD.id)
    host = replace(host, resolve_run=lambda *_: run)
    with write_tx(app.db) as tx:
        assert Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Spelling", "Fix a heading") == 1
    with write_tx(app.db) as tx:
        assert host.current_run(tx, PROJECT, "r2") is None
        with pytest.raises(ApiError, match="forbidden"):
            Lead(tx, LEAD, replace(run), host).input()
        lead = Lead(tx, LEAD, run, host)
        assert lead.input().data.body == "Fix a heading"
    with write_tx(app.db) as tx:
        # A reply arrives in a separate transaction and revalidates the brief.
        assert Lead(tx, LEAD, run, host).record(COPY) == 2
    with write_tx(app.db) as tx:
        triage = Intake(tx, TRIAGER, PROJECT, host)
        scope = triage.triage("r1").scope
        assert not host.permits(tx, TRIAGER, PROJECT, "intake.admit")
        with pytest.raises(ApiError, match="Plugin intake needs a required check"):
            host.permits(tx, REQUESTER, PROJECT, "intake.reply")
        with pytest.raises(ApiError, match="forbidden"):
            triage.accept(scope, "backlog")
        assert not tx.query("SELECT 1 FROM tickets")
        assert triage.accept(scope, "planned") == "AL-1"
    assert seen == [
        Change("intake", "stable", PROJECT, f"intake.{action}", None)
        for action in ("submit", "lead_delivery", "lead_delivery", "classify", "ask")
    ] + [Change("intake", "stable", PROJECT, "intake.admit", "planned")]
    plugin_receipts.record(app, ADMIN, request, decision="revoke", expected_revision=2)
    with pytest.raises(ApiError, match="admin approval"), write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Change", "Body")
    _switch(app, "features", False, 1, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, PROJECT, "intake") == (False, 2)
    assert intake_guard.startup(app.db, bundled.program_plugins_dir()) == "off"
    assert intake_store.reserved_number(app.db, PROJECT, "r1") == 1


@pytest.mark.parametrize("failure", ["refusal", "crash", "invalid"])
def test_failed_checks_never_reserve_a_number_or_expose_exception_text(
    app: AppState, failure: str
) -> None:
    def check(_: Change) -> object:
        if failure == "crash":
            raise RuntimeError("private message")
        return False if failure == "refusal" else 1

    host, _ = mount(app, check)
    with pytest.raises(ApiError, match="Plugin intake") as error, write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Spelling", "Fix a heading")
    assert "private message" not in str(error.value)
    assert not app.db.query("SELECT 1 FROM p_intake_requests")


def test_no_saved_switch_or_old_host_can_replace_current_consent(app: AppState) -> None:
    original, request = bind(app)
    with pytest.raises(ApiError, match="admin approval"):
        _switch(app, "features", True, 0, ADMIN, plugin="intake")
    plugin_receipts.record(app, ADMIN, request, decision="approve", expected_revision=0)
    with pytest.raises(ApiError, match="owner opt-in"):
        _switch(app, "features", True, 0, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, PROJECT, "intake") == (False, 0)
    with pytest.raises(intake_store.UnavailableError), write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, original).submit("r1", "Change", "Body")
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=1)
    _switch(app, "features", True, 0, ADMIN, plugin="intake")
    assert intake_guard.startup(app.db, bundled.program_plugins_dir()) == "off"
    host, _ = bind(app)
    with write_tx(app.db) as tx:
        assert not original.permits(tx, REQUESTER, PROJECT, "intake.submit")
        assert Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Change", "Body") == 1
    plugin_receipts.record(app, ADMIN, request, decision="withdraw", expected_revision=2)
    with pytest.raises(ApiError, match="owner opt-in"), write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Change", "Body")
    assert intake_store.reserved_number(app.db, PROJECT, "r2") is None
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    assert [
        tuple(row)
        for row in app.db.query(
            "SELECT transition, outcome FROM audit_entries WHERE target_id=?"
            " AND action IN ('plugins.enable','plugins.disable') ORDER BY id",
            (PROJECT,),
        )
    ] == [("intake.host.v1/stable", "enabled"), ("intake.host.v1/stable", "disabled")]
    assert intake_guard.startup(app.db, bundled.program_plugins_dir()) == "off"
    with write_tx(app.db) as tx:
        assert not host.permits(tx, REQUESTER, PROJECT, "intake.submit")
        # A later unmarked switch supersedes the issuer even if every other field agrees.
        audit.record(
            tx,
            actor_id=ADMIN.id,
            action="plugins.disable",
            target_id=PROJECT,
            evidence={"plugin": "intake", "revision": 2},
            outcome="disabled",
        )
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=3)
    with pytest.raises(ApiError, match="Intake"):
        _switch(app, "plugins", True, 2, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, PROJECT, "intake") == (False, 2)
    assert intake_guard.startup(app.db, bundled.program_plugins_dir()) == "unavailable"


@pytest.mark.parametrize("lost", ["runner", "provider", "registry", "switch", "effective"])
def test_a_stale_implementation_never_authorizes_a_new_request(app: AppState, lost: str) -> None:
    host, _ = mount(app)
    registry = app.services["plugins"]
    item = registry.get("intake")
    with write_tx(app.db) as tx:
        if lost == "runner":
            item.guard_dispatch = None
        elif lost == "provider":
            item.guard_owner = None
        elif lost == "registry":
            app.services.pop("plugins")
        elif lost == "switch":
            for sql in (
                "UPDATE project_plugins SET revision=revision+1",
                "UPDATE project_plugins SET updated_by='kim'",
                "UPDATE project_feature_state SET revision=revision+1 WHERE feature_id='intake'",
                "DELETE FROM project_feature_state WHERE feature_id='intake'",
            ):
                with pytest.raises(ApiError, match="forbidden"), tx.savepoint():
                    tx.execute(sql)
                    Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Change", "Body")
            for action, outcome, marker in (
                ("plugins.disable", "enabled", "intake.host.v1/stable"),
                ("plugins.enable", "disabled", "intake.host.v1/stable"),
                ("plugins.enable", "enabled", "intake.host.v1/beta"),
                ("plugins.enable", "enabled", None),
            ):
                with pytest.raises(ApiError, match="forbidden"), tx.savepoint():
                    audit.record(
                        tx,
                        actor_id=ADMIN.id,
                        action=action,
                        target_id=PROJECT,
                        evidence={"plugin": "intake", "revision": 1},
                        outcome=outcome,
                        transition=marker,
                    )
                    Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Change", "Body")
            tx.execute("UPDATE project_plugins SET enabled=0 WHERE plugin_id='intake'")
        else:
            registry.enablement_graph = Graph({"intake": item.manifest}, absent={"intake"})
        with pytest.raises((ApiError, intake_store.UnavailableError)):
            Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Change", "Body")
        assert not tx.query("SELECT 1 FROM p_intake_requests")


def test_only_committed_publication_ids_reach_the_current_owner(app: AppState) -> None:
    host, _ = mount(app)
    with write_tx(app.db) as tx:
        with pytest.raises(ValueError), tx.savepoint():
            Prompts(tx, ADMIN, PROJECT, host).publish("Do not retain this", 0)
            raise ValueError
        Intake(tx, ADMIN, PROJECT, host).publish_policy({"ui": "allow"}, 0)
    assert host.notices(ADMIN, PROJECT, "prompt") == ()
    assert host.notices(ADMIN, PROJECT, "policy") == (OwnerNotice(PROJECT, "policy", 1),)
    with write_tx(app.db) as tx:
        Prompts(tx, ADMIN, PROJECT, host).publish("Private directions", 0)
    assert host.notices(ADMIN, PROJECT, "prompt") == (OwnerNotice(PROJECT, "prompt", 1),)
    assert host.notices(ADMIN, PROJECT, "prompt", after=1) == ()
    for actor in (TRIAGER, replace(ADMIN, via="key"), replace(ADMIN, id=TRIAGER.id)):
        with pytest.raises(ApiError):
            host.notices(actor, PROJECT, "prompt")


def test_installation_settings_and_project_visibility_use_different_rights(app: AppState) -> None:
    seen: list[Change] = []

    def track(change: Change) -> bool:
        seen.append(change)
        return True

    host, _ = mount(app, track)
    with write_tx(app.db) as tx:
        assert host.permits(tx, ADMIN, PROJECT, "intake.policy_edit")
        assert not host.permits(tx, TRIAGER, PROJECT, "intake.policy_edit")
        with pytest.raises(ApiError, match="forbidden"):
            host.permits(tx, replace(ADMIN, via="key"), PROJECT, "intake.policy_publish")
        with pytest.raises(ApiError, match="forbidden"):
            Intake(tx, TRIAGER, PROJECT, host).set_visibility("ticket", 0)
        now = str(intake_reopened.closed(tx, PROJECT))
        assert Intake(tx, ADMIN, PROJECT, host).set_visibility("ticket", 0, now) == 1
        assert seen == [Change("intake", "stable", PROJECT, "intake.requester_view", None)]
