"""CL-936: a plugin hears what happened after it was saved, and only what it may hear."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.hook_events import event_declarations
from crewhub_loops.domain.plugin_permissions import AccessRequest, may_listen
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher, Registry, hookimpl
from crewhub_loops.hooks.events import EventDecl
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.plugins.after_events import EVERY_S, TRIES, AfterEvents
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from test_hooks_loading import _loader_alone, plugin
from test_plugin_permissions import ADMIN, MEMBER, _install, _switch
from test_plugin_permissions import app as app
from test_plugin_receipts import approve, declared, mount

Heard = list[dict[str, Any]]


def plain(plugin_id: str = "demo", *, listens: bool = True) -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": plugin_id,
            "title": plugin_id.title(),
            "sdk": 2,
            "version": "1.0.0",
            "requires": {"hooks": ">=2.10.0"},
            "listens": listens,
        }
    )


def said_yes(app: AppState, plugin_id: str = "demo") -> None:
    """The switch as it stands was put on by a person who said yes to the listening."""
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome)"
            " SELECT 't', updated_by, 'plugins.enable', project_id, json_object('plugin', plugin_id,"
            " 'revision', revision, 'listens', json('true')), 'enabled' FROM project_plugins"
            " WHERE plugin_id = ?",
            (plugin_id,),
        )


def subscriber(listen: Callable[[dict[str, Any]], None]) -> Callable[..., None]:
    @hookimpl("after_event")
    def told(
        event_type: str, ticket_id: str | None, seq: int, project: str, payload: dict[str, Any]
    ) -> None:
        listen({"type": event_type, "seq": seq, "project": project, "payload": payload})

    return told


def hearing(
    app: AppState, *plugins: tuple[PluginManifest, Callable[[dict[str, Any]], None]]
) -> list[AfterEvents]:
    """The real registration, dispatcher and approval, as the loader joins them at the start."""
    manifests = {manifest.id: manifest for manifest, _ in plugins}
    app.services["plugins"] = registry = PluginRegistry(
        {i: Installed(m, Path()) for i, m in manifests.items()}, enablement_graph=Graph(manifests)
    )
    table = Registry(SPECS)
    registrations = []
    for rank, (manifest, listen) in enumerate(plugins):
        ctx = Sdk2Context(manifest, app.db, app.bus, APIRouter(), lambda _: None)
        module = ModuleType(manifest.id)
        module.__dict__["register"] = lambda context, listen=listen: context.hooks.register(
            subscriber(listen)
        )
        registrations.append(hook_load.collect(manifest, module, ctx, rank))
        loader._mount_sdk2(FastAPI(), registry, manifest, ctx)
    table.publish(registrations)
    dispatcher = Dispatcher(table, events=[EventDecl(*d) for d in event_declarations()])
    dispatcher.enablement_graph = Graph(manifests)
    app.services[hook_load.HOOKS_SERVICE_KEY] = dispatcher
    hearers = hook_load.after_events(
        app.services,
        app.db,
        app.feature_states,
        lambda project, plugin: loader._switched_on(app, project, plugin),
    )
    for hearer in hearers:
        hearer.begin()
    return hearers


def emit(app: AppState, type_: str, project: str | None = "pr_1", **payload: Any) -> int:
    with write_tx(app.db) as tx:
        return tx.emit(type_, actor_id="ada", project_id=project, payload=payload)


def test_an_edited_comment_says_two_ids_and_no_name(app: AppState) -> None:
    _install(app)
    said_yes(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    seq = emit(app, "comment.updated", commentId="c1", parentId="c0", newMentions=["sam"])
    hearer.run()
    assert heard == [
        {
            "type": "comment.updated",
            "seq": seq,
            "project": "pr_1",
            "payload": {"commentId": "c1", "parentId": "c0"},
        }
    ]


@pytest.mark.parametrize("kind", ["project.updated", "repo.updated", "label.updated"])
def test_a_plugin_hears_which_fields_changed_and_not_the_values(app: AppState, kind: str) -> None:
    _install(app)
    said_yes(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    values = {"old": {"name": "before"}, "new": {"name": "after"}, "fullName": "acme/before"}
    emit(app, kind, changed=["name"], **values)
    hearer.run()
    assert [event["payload"] for event in heard] == [{"changed": ["name"]}]


def test_a_change_that_is_taken_back_is_never_told_and_a_saved_one_once(app: AppState) -> None:
    _install(app)
    said_yes(app)
    emit(app, "comment.updated", commentId="before")  # no plugin was there yet
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    with pytest.raises(RuntimeError), write_tx(app.db) as tx:
        tx.emit("comment.updated", actor_id="ada", project_id="pr_1", payload={"commentId": "no"})
        assert not heard
        raise RuntimeError
    hearer.run()
    assert not heard
    emit(app, "comment.updated", commentId="yes")
    assert not heard
    hearer.run()
    hearer.run()
    (again,) = hearing(app, (plain(), heard.append))  # a restart goes on where it was
    again.run()
    assert [event["payload"] for event in heard] == [{"commentId": "yes"}]


def test_what_is_for_one_person_or_for_admins_reaches_no_plugin(app: AppState) -> None:
    _install(app)
    said_yes(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    for type_ in ("dm.created", "intake.notice", "owner-request.updated", "agent.updated"):
        emit(app, type_, recipientId="ada", userId="ada", threadId="t1")
    emit(app, "a.type.nobody.knows")
    emit(app, "comment.updated", project=None, commentId="nowhere")
    emit(app, "project.updated", changed=["name"], name="Secret plan")
    hearer.run()
    assert [(event["type"], event["payload"]) for event in heard] == [
        ("project.updated", {"changed": ["name"]})
    ]


def test_the_approval_is_read_again_before_every_event(app: AppState) -> None:
    _install(app)
    heard: Heard = []
    manifest = declared(guard=False, listens=True)
    (hearer,) = hearing(app, (manifest, heard.append))
    request = _request(app)
    emit(app, "comment.updated", commentId="not approved")
    hearer.run()
    assert not heard
    approve(app, request)
    emit(app, "comment.updated", commentId="approved")
    emit(app, "comment.updated", project="pr_2", commentId="another project")

    def withdraw(event: dict[str, Any]) -> None:
        heard.append(event)
        plugin_receipts.record(app, ADMIN, request, decision="revoke", expected_revision=1)

    (hearer,) = hearing(app, (manifest, withdraw))
    emit(app, "comment.updated", commentId="right after")
    hearer.run()
    (dropped,) = hearing(app, (plain(), heard.append))  # a version that asks no access any more
    emit(app, "comment.updated", commentId="no longer declared")
    dropped.run()
    assert [event["payload"] for event in heard] == [{"commentId": "approved"}]


def _request(app: AppState) -> Any:
    reviewed = app.services["plugins"].get("demo").current_review()
    assert reviewed is not None
    return AccessRequest.declared("pr_1", reviewed)


def test_an_approval_covers_listening_only_when_it_says_so(app: AppState) -> None:
    _install(app)
    heard: Heard = []
    approve(app, mount(app, declared(guard=False)))  # the version before listened to nothing
    (stored,) = app.db.query("SELECT scope FROM plugin_permission_receipts")
    assert "listens" not in stored["scope"]  # as every approval from before the word existed
    listening = declared(guard=False, listens=True)
    (hearer,) = hearing(app, (listening, heard.append))
    emit(app, "comment.updated", commentId="an old approval")
    hearer.run()
    assert not heard and not loader._switched_on(app, "pr_1", "demo")
    approve(app, _request(app), 1)
    emit(app, "comment.updated", commentId="approved to listen")
    hearer.run()
    assert [event["payload"] for event in heard] == [{"commentId": "approved to listen"}]
    mount(app, declared(guard=False))  # a version that stops asks less, so nobody approves again
    assert loader._switched_on(app, "pr_1", "demo")


@pytest.mark.parametrize("access", [True, False])
def test_a_plugin_that_listens_without_saying_so_is_refused(app: AppState, access: bool) -> None:
    def manifest(listens: bool) -> PluginManifest:
        return declared(guard=False, listens=listens) if access else plain(listens=listens)

    _install(app)
    with pytest.raises(PluginError, match="its plugin.json must say listens"):
        hearing(app, (manifest(False), lambda _: None))
    assert hearing(app, (manifest(True), lambda _: None))


def _words(app: AppState) -> list[tuple[int, bool]]:
    rows = app.db.query(
        "SELECT json_extract(evidence, '$.revision') AS revision,"
        " json_type(evidence, '$.listens') AS said FROM audit_entries"
        " WHERE action = 'plugins.enable' ORDER BY id"
    )
    return [(row["revision"], row["said"] == "true") for row in rows]


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_a_plugin_that_is_on_and_starts_to_listen_hears_nothing_until_a_person_says_yes(
    app: AppState, route: str
) -> None:
    _install(app)
    heard: Heard = []
    _switch(app, route, True, 1)  # the version before, put on by a signed-in admin
    (hearer,) = hearing(app, (plain(), heard.append))
    emit(app, "comment.updated", commentId="a new version")
    hearer.run()
    assert not heard and loader._switched_on(app, "pr_1", "demo")  # the rest of it works
    _switch(app, route, True, 2, listens=True)
    emit(app, "comment.updated", commentId="yes")
    emit(app, "comment.updated", project="pr_2", commentId="another project")
    hearer.run()
    assert [event["payload"] for event in heard] == [{"commentId": "yes"}]
    assert _words(app) == [(2, False), (3, True)]


@pytest.mark.parametrize("route", ["plugins", "features"])
def test_only_a_signed_in_person_says_yes_and_only_for_the_switch_as_it_stands(
    app: AppState, route: str
) -> None:
    _install(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    key = replace(ADMIN, via="key")
    for actor in (key, replace(ADMIN, kind="agent", via="key"), MEMBER):
        with pytest.raises(ApiError):
            _switch(app, route, True, 1, actor, listens=True)
    assert not _words(app)
    _switch(app, route, True, 1, key)  # a command puts it on, without the word
    _switch(app, route, True, 2, listens=True)
    _switch(app, route, False, 3)
    _switch(app, route, True, 4)  # on again, and nobody asked
    emit(app, "comment.updated", commentId="no")
    hearer.run()
    assert not heard and _words(app) == [(2, False), (3, True), (5, False)]


@pytest.mark.parametrize("gone", ["off", "archived", "removed"])
def test_a_plugin_hears_nothing_from_the_moment_its_switch_is_gone(
    app: AppState, gone: str
) -> None:
    _install(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    said_yes(app)
    emit(app, "comment.updated", commentId="before")
    hearer.run()
    if gone == "removed":
        app.services["plugins"].installed.pop("demo")
    else:
        with app.db.write() as conn:
            conn.execute(
                "UPDATE project_plugins SET enabled = 0"
                if gone == "off"
                else "UPDATE projects SET archived_at = 't' WHERE id = 'pr_1'"
            )
    emit(app, "comment.updated", commentId="after")
    hearer.run()
    assert [event["payload"] for event in heard] == [{"commentId": "before"}]
    assert not may_listen(app.services["plugins"].get("demo"), app.db, "pr_1")  # the page too


def test_the_yes_of_somebody_else_than_who_set_the_switch_does_not_count(app: AppState) -> None:
    _install(app)
    hearing(app, (plain(), lambda _: None))
    said_yes(app)
    item = app.services["plugins"].get("demo")
    assert may_listen(item, app.db, "pr_1")
    with app.db.write() as conn:
        conn.execute("UPDATE project_plugins SET updated_by = 'kim'")
    assert not may_listen(item, app.db, "pr_1")


def test_a_yes_to_another_plugin_does_not_count(app: AppState) -> None:
    _install(app)
    heard: Heard = []
    others: Heard = []
    first, second = hearing(app, (plain(), heard.append), (plain("other"), others.append))
    _switch(app, "plugins", True, 0, plugin="other", listens=True)  # revision 1, as demo has
    with app.db.write() as conn:
        conn.execute("UPDATE project_plugins SET updated_by = 'kim' WHERE plugin_id = 'demo'")
    emit(app, "comment.updated", commentId="x")
    first.run()
    second.run()
    assert others and not heard


def test_what_happened_while_it_was_off_is_not_told_later(app: AppState) -> None:
    _install(app)
    said_yes(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    for on, text in ((0, "off"), (1, "on")):
        with app.db.write() as conn:
            conn.execute("UPDATE project_plugins SET enabled = ? WHERE project_id = 'pr_1'", (on,))
        emit(app, "comment.updated", commentId=text)
        hearer.run()
    assert [event["payload"] for event in heard] == [{"commentId": "on"}]


def test_a_failing_plugin_is_tried_again_and_then_passed_by(app: AppState) -> None:
    _install(app)
    said_yes(app)
    tried: Heard = []

    def fail(event: dict[str, Any]) -> None:
        tried.append(event)
        if event["payload"]["commentId"] == "bad":
            raise RuntimeError("private words")

    (hearer,) = hearing(app, (plain(), fail))
    emit(app, "comment.updated", commentId="bad")
    emit(app, "comment.updated", commentId="good")
    for _ in range(TRIES):
        assert "good" not in [event["payload"]["commentId"] for event in tried]
        hearer.run()
    assert [e["payload"]["commentId"] for e in tried] == ["bad"] * TRIES + ["good"]


def test_two_plugins_cannot_keep_each_other_going(app: AppState) -> None:
    _install(app)
    said_yes(app)
    with app.db.write() as conn:
        conn.execute("INSERT INTO project_plugins VALUES ('pr_1', 'other', 1, 1, 't', 'ada')")
    said_yes(app, "other")
    heard: Heard = []

    def answer(event: dict[str, Any]) -> None:
        heard.append(event)
        emit(app, "comment.updated", commentId="an answer")

    hearers = hearing(app, (plain(), answer), (plain("other"), answer))
    emit(app, "comment.updated", commentId="a person")
    for _ in range(3):
        for hearer in hearers:
            hearer.run()
    assert [event["payload"]["commentId"] for event in heard] == ["a person", "a person"]


@pytest.mark.parametrize("change", ["role = 'member'", "disabled = 1"])
def test_the_yes_ends_with_the_role_of_the_admin_who_gave_it(app: AppState, change: str) -> None:
    _install(app)
    heard: Heard = []
    (hearer,) = hearing(app, (plain(), heard.append))
    said_yes(app)
    with app.db.write() as conn:
        conn.execute(f"UPDATE users SET {change} WHERE principal_id = 'ada'")
    emit(app, "comment.updated", commentId="after")
    hearer.run()
    assert not heard and loader._switched_on(app, "pr_1", "demo")  # the rest of it works


HEARING = """
from crewhub_loops.hooks import hookimpl

def register(ctx):
    @hookimpl("after_event")
    def told(event_type, payload):
        pass

    ctx.hooks.register(told)
"""


def test_the_server_starts_the_telling_with_the_timers_and_stops_it(tmp_path: Path) -> None:
    plugin(tmp_path / "plugins", "demo", HEARING, listens=True)
    registry = _loader_alone(tmp_path, tmp_path / "plugins")
    db = registry.after_events[0]._db

    def mark() -> int:
        return int(
            db.query("SELECT seq FROM plugin_event_marks WHERE plugin_id = 'demo'")[0]["seq"]
        )

    async def start_and_stop() -> None:
        loader.start_plugin_timers(registry)
        (timer,) = registry.timers
        assert (timer.plugin_id, timer.seconds) == ("demo", EVERY_S)
        with db.write() as conn:
            conn.execute("INSERT INTO principals VALUES ('ada', 'user', 'Ada', 't')")
        before = mark()
        with write_tx(db) as tx:
            tx.emit("onboarding.updated", actor_id="ada")
        assert await loader.stop_plugin_timers(registry)
        timer.fn()  # after the stop nothing is told and nothing is written
        assert mark() == before
        registry.after_events[0].run()
        assert mark() > before

    asyncio.run(start_and_stop())
