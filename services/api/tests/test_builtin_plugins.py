"""CL-859: a built-in plugin that is not running is seen with its reason, and an admin removes and restores one."""

import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.feature_catalogue import _switch_and_read, get_project_catalogue
from crewhub_loops.api.routers.plugins import list_plugins
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.feature_catalogue import PutFeatureStateRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_decider, features, lifecycle, plugin_answers, reports
from crewhub_loops.domain.builtin_plugins import builtins, set_removed, try_again
from crewhub_loops.domain.feature_catalogue import project_catalogue
from crewhub_loops.domain.in_time import MOST_LATE, InTime
from crewhub_loops.domain.nudge_switch import intervenes, intervening_projects
from crewhub_loops.plugins import bundled, fit
from crewhub_loops.plugins.bundled import BuiltinState
from crewhub_loops.plugins.loader import PluginRegistry, setup_plugins
from crewhub_loops.plugins.who_decides import who_decides
from crewhub_loops.watchdog import scheduled_setup
from crewhub_loops.watchdog.shadow_setup import wire_builtins
from lifecycle_world import hand_over_row
from test_plugin_left_out import add, state_for
from test_release_report_recovery import _at, _draft, _publish
from test_release_report_shadow import state as state  # noqa: PLC0414 - the fixture

ADA = Principal("ada", "user", "Ada", via="session", role="admin")


def app_of(db: Database, *states: BuiltinState, **settings: Any) -> Any:
    said = {"plugins_dir": Path(), "builtin_nudges_decide": "off", "builtin_report_decides": "off"}
    app = SimpleNamespace(db=db, bus=None, settings=SimpleNamespace(**said | settings))
    return app, PluginRegistry(builtins=list(states))


def test_an_admin_removes_and_restores_a_built_in(project_db: Database) -> None:
    """The feature stops at once, the project switch stays, and a stale click is refused."""
    db = project_db
    features.set_feature(db, None, "alpha", "watchdog_nudge", True, revision=0, actor_id="ada")
    app, registry = app_of(db, BuiltinState("watchdog-nudge", "ok"))

    def change(removed: bool, revision: int, who: Principal = ADA) -> None:
        reason = "too loud" if removed else ""
        set_removed(app, "watchdog-nudge", removed, reason=reason, revision=revision, principal=who)

    for who in (replace(ADA, via="api_key"), Principal("bot", "agent", "Bot", via="api_key")):
        with pytest.raises(ApiError) as refused:
            change(True, 0, who)
        assert refused.value.code == "forbidden"
    assert intervenes(db, "pr_1") and intervening_projects(db) == {"pr_1"}
    change(True, 0)
    assert not intervenes(db, "pr_1") and intervening_projects(db) == set()
    now = builtins(db, registry)["watchdog-nudge"]
    assert (now.state, now.reason, now.removed_by) == ("removed", "too loud", "ada")
    assert (now.revision, now.pending) == (1, "removal")
    entry = next(e for e in project_catalogue(db, registry, "pr_1") if e.id == "watchdog-nudge")
    assert entry.removed is not None and entry.removed.reason == "too loud"
    assert (entry.value, entry.reason) == (True, "plugin_removed")
    for removed, revision in ((True, 1), (False, 0)):  # removed already; an old page
        with pytest.raises(ApiError) as stale:
            change(removed, revision)
        assert stale.value.code == "version_conflict"
    change(False, 1)  # the package this repository ships loads, so it may come back
    assert intervenes(db, "pr_1")
    after = PluginRegistry(builtins=[BuiltinState("watchdog-nudge", "removed", "too loud")])
    assert builtins(db, after)["watchdog-nudge"].pending == "restore"
    change(True, 1)
    done = db.query("SELECT action FROM audit_entries WHERE target_id = 'watchdog-nudge'")
    assert sorted(r["action"] for r in done) == [
        "plugins.builtin.remove",
        "plugins.builtin.remove",
        "plugins.builtin.restore",
    ]


def decides_and_is_shut(
    app: Any, monkeypatch: pytest.MonkeyPatch, name: str, **how: Any
) -> tuple[InTime, ...]:
    """This built-in decides and stays closed; `decides=False`: it only runs along."""
    two = name in plugin_answers.FEATURES
    asked = tuple(InTime(name) for _ in range(1 + two))
    judge: Any = SimpleNamespace(**{"decides": True, "available": True, "in_time": asked[0]} | how)
    app.services = {"scheduled_decider": judge} if name == "scheduled-tasks" else {}
    if two:
        monkeypatch.setattr(plugin_answers, "_armed", ({name: asked}, None, None))
    elif name == "automations":
        automation_decider.use(app.db, judge)
    else:
        lifecycle.use(app.db, {name: judge})  # type: ignore[dict-item]
    for place in asked:
        for _ in range(MOST_LATE):
            place._was_late()
        assert place.shut
    return asked


SEVEN = sorted({*lifecycle.FEATURES, *plugin_answers.FEATURES, "automations", "scheduled-tasks"})


@pytest.mark.parametrize("name", SEVEN)
def test_an_admin_lets_a_plugin_be_asked_again_and_two_clicks_open_once(
    project_db: Database, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    app, registry = app_of(project_db, BuiltinState(name, "ok"))
    asked = decides_and_is_shut(app, monkeypatch, name)
    for who in (
        replace(ADA, via="api_key"),
        replace(ADA, id="bob", role="member"),
        Principal("bot", "agent", "Bot", via="api_key"),
    ):
        with pytest.raises(ApiError) as refused:
            try_again(app, registry, name, principal=who)
        assert refused.value.code == "forbidden" and all(place.shut for place in asked)
    both, heard = threading.Barrier(2), []

    def click() -> None:
        both.wait(5)
        try:
            try_again(app, registry, name, principal=ADA)
            heard.append("open")
        except ApiError as exc:
            heard.append(exc.message)

    clicks = [threading.Thread(target=click) for _ in range(2)]
    for one in clicks:
        one.start()
    for one in clicks:
        one.join(5)
    assert sorted(heard) == ["This plugin is not paused for late answers", "open"]
    done = project_db.query("SELECT actor_id, action, target_id, outcome FROM audit_entries")
    assert [tuple(r) for r in done] == [("ada", "plugins.builtin.retry", name, "reopened")]
    for place in asked:
        assert not place.closed and not place.busy  # and nobody was asked by the click
        for late in range(MOST_LATE):
            assert not place.shut, late
            place._was_late()
        assert place.shut


def test_the_row_that_says_slow_can_be_opened_only_while_the_lists_are_closed(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, registry = app_of(project_db, BuiltinState("watchdog-nudge", "ok"))
    writes, lists = decides_and_is_shut(app, monkeypatch, "watchdog-nudge")

    def said() -> str:
        return who_decides(app.services, project_db, builtins(project_db, registry))[
            "watchdog-nudge"
        ]

    assert said() == "too_late"
    writes.reopen()
    assert said() == "slow"  # only now the row says so, and has the button
    try_again(app, registry, "watchdog-nudge", principal=ADA)
    assert not lists.shut and said() == "plugin"
    lists._was_late()  # late once: closed for a minute by itself, that is no closing to undo
    assert lists.closed and said() == "plugin"
    with pytest.raises(ApiError, match="is not paused for late answers"):
        try_again(app, registry, "watchdog-nudge", principal=ADA)
    assert lists.closed


@pytest.mark.parametrize("why", ["runs along", "removed", "taken out now", "did not start", "gone"])
def test_a_plugin_that_is_stopped_for_another_reason_is_not_opened(
    project_db: Database, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    name = "watchdog-nudge" if "out" in why else "deploy"
    state = {"removed": "removed", "did not start": "unavailable"}.get(why, "ok")
    app, registry = app_of(project_db, *([] if why == "gone" else [BuiltinState(name, state)]))
    asked = decides_and_is_shut(app, monkeypatch, name, decides=why != "runs along")
    if why == "taken out now":
        set_removed(app, name, True, reason="x", revision=0, principal=ADA)
    with pytest.raises(ApiError, match="is not paused for late answers") as refused:
        try_again(app, registry, name, principal=ADA)
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "not_paused"})
    assert all(place.shut for place in asked)
    said = project_db.query("SELECT 1 FROM audit_entries WHERE action = 'plugins.builtin.retry'")
    assert said == []


def test_without_a_line_in_the_audit_a_plugin_stays_closed(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, registry = app_of(project_db, BuiltinState("deploy", "ok"))
    (place,) = decides_and_is_shut(app, monkeypatch, "deploy")

    def full(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("crewhub_loops.domain.builtin_plugins.audit.record", full)
    with pytest.raises(OSError, match="disk full"):
        try_again(app, registry, "deploy", principal=ADA)
    assert place.shut
    place._was_late()  # a question that began while it was open for a moment
    assert place.shut


def test_a_package_that_cannot_start_is_not_restored(
    project_db: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, registry = app_of(project_db)
    set_removed(app, "release-report", True, reason="x", revision=0, principal=ADA)
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: tmp_path)
    with pytest.raises(ApiError) as refused:
        set_removed(app, "release-report", False, reason="", revision=1, principal=ADA)
    assert refused.value.code == "conflict"
    assert builtins(project_db, registry)["release-report"].state == "removed"


DECIDES = {
    "release-report": "builtin_report_decides",
    "watchdog-nudge": "builtin_nudges_decide",
}


@pytest.mark.parametrize("name", list(DECIDES))
def test_a_restore_the_next_start_would_stop_on_is_refused(
    project_db: Database, tmp_path: Path, name: str
) -> None:
    """The settings name another plugins folder, without the package: only a server on which the
    plugin does not decide starts from it."""
    app, registry = app_of(project_db, plugins_dir=tmp_path, **{DECIDES[name]: "on"})
    set_removed(app, name, True, reason="x", revision=0, principal=ADA)
    with pytest.raises(ApiError) as refused:
        set_removed(app, name, False, reason="", revision=1, principal=ADA)
    assert refused.value.code == "conflict" and "bundled_missing" in refused.value.message
    assert builtins(project_db, registry)[name].state == "removed"
    setattr(app.settings, DECIDES[name], "off")
    set_removed(app, name, False, reason="", revision=1, principal=ADA)


def start(db: Database, folder: Path, name: str) -> tuple[Any, PluginRegistry]:
    """A start with an empty plugins folder while the setting says that this plugin decides."""
    app = state_for(folder, db)
    setattr(app.settings, DECIDES[name], "on")
    return app, setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), app)


def test_without_the_automations_package_the_server_starts_and_its_rules_wait(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = state_for(tmp_path, project_db)
    app.settings.automations_plugin = "on"
    registry = setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), app)
    try:
        assert automation_decider.paused(project_db)
        assert "automations: not in this program; no automation rule runs" in caplog.text
        assert (
            "CHL_AUTOMATIONS_PLUGIN is on and needs it. Put the package back, or set CHL_AUTOMATIONS_PLUGIN back to off"
            in caplog.text
        )
        found = builtins(project_db, registry)["automations"]
        assert (found.state, found.reason) == ("unavailable", "bundled_missing")
        app.services["plugins"] = registry
        (shown,) = [b for b in list_plugins(app, ADA).builtins if b.id == "automations"]
        assert (shown.waits, shown.removable) == (True, False)
    finally:
        automation_decider.use(project_db, None)


def test_without_the_nudge_package_nobody_is_nudged_and_an_admin_sees_it(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app, _ = start(project_db, tmp_path, "watchdog-nudge")
    made = wire_builtins(app, app.settings)
    assert made is not None
    try:
        assert new_work_waits(app, "watchdog-nudge")  # never core's own nudge beside it
        assert "watchdog-nudge: not in this program; NOBODY IS NUDGED" in caplog.text
        assert (
            "CHL_BUILTIN_NUDGES_DECIDE is on and needs it. Put the package back, or set CHL_BUILTIN_NUDGES_DECIDE back to off"
            in caplog.text
        )
        (shown,) = [b for b in list_plugins(app, ADA).builtins if b.id == "watchdog-nudge"]
        assert (shown.state, shown.reason, shown.waits) == ("unavailable", "bundled_missing", True)
    finally:
        made.close(stopped=True, deadline=0.0)


def test_with_the_nudges_removed_the_server_starts_and_nudges_nothing(
    project_db: Database, tmp_path: Path
) -> None:
    db = project_db
    features.set_feature(db, None, "alpha", "watchdog_nudge", True, revision=0, actor_id="ada")
    removal, _ = app_of(db)
    set_removed(removal, "watchdog-nudge", True, reason="loud", revision=0, principal=ADA)
    app, registry = start(db, tmp_path, "watchdog-nudge")
    made = wire_builtins(app, app.settings)
    assert made is not None and plugin_answers.decides("watchdog-nudge")
    try:
        assert not intervenes(db, "pr_1")
        entry = next(e for e in project_catalogue(db, registry, "pr_1") if e.id == "watchdog-nudge")
        assert (entry.reason, entry.removed and entry.removed.reason) == ("plugin_removed", "loud")
    finally:
        made.close(stopped=True, deadline=0.0)


def test_without_the_report_package_a_report_waits_and_is_written_when_it_is_back(
    state: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = state.db
    _publish(db, None, _draft(db, monkeypatch))
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 5)
    nick = Principal("nick", "user", "Nick", via="session", role="admin")
    app, _ = start(db, tmp_path, "release-report")
    made = wire_builtins(app, app.settings)
    assert made is not None
    try:
        assert "release-report: not in this program; no release report" in caplog.text
        assert (
            "CHL_BUILTIN_REPORT_DECIDES is on and needs it. Put the package back, or set CHL_BUILTIN_REPORT_DECIDES back to off"
            in caplog.text
        )
        (shown,) = [b for b in list_plugins(app, nick).builtins if b.id == "release-report"]
        assert (shown.state, shown.waits) == ("unavailable", True)
        _at(monkeypatch, 60)
        reports.retry_due_release_report(db, None)
        assert db.query("SELECT 1 FROM reports") == []  # and never by core's own words
    finally:
        made.close(stopped=True, deadline=0.0)
    made = wire_builtins(state, app.settings)  # the package that ships
    assert made is not None
    try:
        for minutes in (120, 180, 240):
            _at(monkeypatch, minutes)
            reports.retry_due_release_report(db, None)
        assert db.query_one("SELECT count(*) FROM reports")[0] == 1
    finally:
        made.close(stopped=True, deadline=0.0)


def test_with_the_reports_removed_the_server_starts_and_a_report_stays_due(
    state: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = state.db
    due = "SELECT count(*) FROM releases WHERE report_retry_at IS NOT NULL"
    _publish(db, None, _draft(db, monkeypatch))  # it could not be saved: due
    nick = Principal("nick", "user", "Nick", via="session", role="admin")
    removal, _ = app_of(db)
    set_removed(removal, "release-report", True, reason="quiet", revision=0, principal=nick)
    app, registry = start(db, tmp_path, "release-report")
    made = wire_builtins(app, app.settings)
    assert made is not None
    try:
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 5)
        _at(monkeypatch, 60)
        reports.retry_due_release_report(db, None)  # looked at, and only moved
        assert db.query_one(due)[0] == 1 and db.query("SELECT 1 FROM reports") == []
        project = db.query_one("SELECT project_id FROM releases")[0]
        entry = next(
            e for e in project_catalogue(db, registry, project) if e.id == "release-report"
        )
        assert (entry.reason, entry.removed and entry.removed.reason) == ("plugin_removed", "quiet")
    finally:
        made.close(stopped=True, deadline=0.0)


# the setting that hands each feature to its package
SETTING = DECIDES | {
    "automations": "automations_plugin",
    "scheduled-tasks": "scheduled_decider",
    "deploy": "lifecycle_decider",
    "milestones": "lifecycle_decider",
    "releases": "lifecycle_decider",
}


def new_work_waits(app: Any, name: str) -> bool:
    """What the feature's own code asks before it begins something new."""
    if name in DECIDES:  # no answer: no nudge goes and a report stays due
        return plugin_answers.decides(name) and plugin_answers.ask(name, object, app.db) is None
    if name == "automations":  # its events wait
        return automation_decider.paused(app.db)
    if name == "scheduled-tasks":  # no slot is judged, so none is written
        judge = app.services["scheduled_decider"]
        return judge is not None and judge.decides and judge.unavailable
    try:
        lifecycle.require_new(app.services, name)  # type: ignore[arg-type]
    except ApiError as refused:
        return refused.status == 503
    return False


@pytest.mark.parametrize("ours", [True, False], ids=["damaged", "own-folder"])
@pytest.mark.parametrize("name", sorted(fit.NOT_OURS_IS_LEFT_OUT))
def test_a_left_out_package_that_would_decide_is_never_silently_gone(
    project_db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, ours: bool
) -> None:
    """The setting says that the package decides, and the package is left out: damaged in the
    program's own folder, or somebody's folder of that name in a plugins folder of their own. The
    server starts, the others go on, and an admin sees on the screen which of the two it is: new
    work waits, or the server's own rules go on."""
    add(tmp_path, name)
    if ours:
        for module in (bundled, scheduled_setup):
            monkeypatch.setattr(module, "program_plugins_dir", lambda: tmp_path)
    app = state_for(tmp_path, project_db)
    app.settings.watchdog_mode = "nudge"
    lets_decide = "plugin" if SETTING[name].endswith("_decider") else "on"
    setattr(app.settings, SETTING[name], lets_decide)
    if name in bundled.LIFECYCLES:
        hand_over_row(project_db)
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), app)
    app.services["scheduled_decider"] = scheduled_setup.make_decider(app, app.settings)
    made = wire_builtins(app, app.settings)

    def put(enabled: bool, revision: int) -> Any:
        body = PutFeatureStateRequest(enabled=enabled, revision=revision)
        return _switch_and_read(app, "alpha", name, body, ADA)

    try:
        rows = {e.id: e for e in get_project_catalogue("alpha", app, ADA).entries}
        on = rows[name] if rows[name].value else put(True, rows[name].revision or 0)
        waits = new_work_waits(app, name)
        # in a folder of one's own these four go on by the server's own rules
        assert waits == (ours or name in {"automations", "release-report", "watchdog-nudge"})
        assert (on.value, on.left_out) == (True, "reserved_id")
        assert on.reason == ("package_unavailable" if waits else None)
        # Deploy, Releases and Milestones decide together, and the other two are not in this folder
        with_it = bundled.LIFECYCLES - {name} if ours and name in bundled.LIFECYCLES else set()
        assert {n for n in SETTING if n != name and new_work_waits(app, n)} == with_it
        (told,) = list_plugins(app, ADA).left_out  # Settings > Plugins: and what helps
        assert told.id == name and "put back the folder of this version" in told.message
        off = put(False, on.revision or 0)  # a person can always switch it off
        assert (off.value, off.reason, off.left_out) == (False, None, "reserved_id")
    finally:
        automation_decider.use(project_db, None)
        lifecycle.use(project_db, {})
        if made is not None:
            made.close(stopped=True, deadline=0.0)
