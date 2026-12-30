"""CL-862: Deploy, Releases and Milestones go to their packages in one act, all three or none, and back. The real start
with the packages that ship, in memory."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.routers import plugins as plugins_router
from crewhub_loops.api.routers.plugins import list_plugins
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import automation_decider, lifecycle, plugin_answers
from crewhub_loops.domain.builtin_plugins import Builtin
from crewhub_loops.plugins import bundled, lifecycle_setup
from crewhub_loops.plugins.secrets import SecretStore
from crewhub_loops.plugins.who_decides import who_decides
from crewhub_loops.settings import Settings
from lifecycle_world import hand_over_row, start

ALL = bundled.LIFECYCLES


def deciding(db):
    return {f for f, judge in lifecycle._deciders[db].items() if judge.decides}


def row(db):
    return db.query_one("SELECT value FROM meta WHERE key = ?", (lifecycle_setup.SINCE,))


def answer(db, registry, role, **services):
    secrets = SecretStore(db, Bus(), Path("/not-there/key"))
    state = SimpleNamespace(
        db=db, services={"plugins": registry, "plugin_secrets": secrets, **services}
    )
    who = Principal(id="ada", kind="user", display_name="Ada", via="session", role=role)
    return list_plugins(state, who).model_dump(mode="json", by_alias=True)


def shown(db, registry, role):
    return answer(db, registry, role).get("handOver", "not in the answer")


def by(db, registry, **services):
    return {d["id"]: d["by"] for d in answer(db, registry, "admin", **services)["decides"]}


def test_all_three_go_over_at_one_start_and_back_at_another(project_db, monkeypatch):
    registry = start(ALL, "plugin", project_db, monkeypatch)
    since = row(project_db)["value"]
    assert deciding(project_db) == registry.deciding_lifecycles == ALL
    assert shown(project_db, registry, "admin") == {
        "since": since,
        "notReady": [],
        "paused": [],
    }
    assert shown(project_db, registry, "member") == "not in the answer"
    start(ALL, "plugin", project_db, monkeypatch)
    assert row(project_db)["value"] == since  # a later start does not begin again

    registry = start(ALL, "core", project_db, monkeypatch)
    assert (deciding(project_db), row(project_db), registry.hand_over) == (set(), None, None)


@pytest.mark.parametrize("gone", sorted(ALL))
def test_when_one_cannot_be_asked_at_the_first_start_none_goes_over(
    project_db, monkeypatch, caplog, gone
):
    registry = start(ALL - {gone}, "plugin", project_db, monkeypatch)
    assert (deciding(project_db), row(project_db)) == (set(), None)
    for feature in ALL:  # the server does the work of all three, and nothing waits
        lifecycle.require_new({"plugins": registry}, feature)
    (told,) = [r.getMessage() for r in caplog.records if "NOT handed" in r.getMessage()]
    assert f"packages: {gone} cannot" in told and "back to core NOW" in told
    assert shown(project_db, registry, "admin") == {
        "since": None,
        "notReady": [gone],
        "paused": [],
    }
    assert shown(project_db, registry, "member") == "not in the answer"


@pytest.mark.parametrize("gone", sorted(ALL))
def test_once_they_decide_a_package_that_goes_missing_stops_only_its_own_new_work(
    project_db, monkeypatch, gone
):
    start(ALL, "plugin", project_db, monkeypatch)
    registry = start(ALL - {gone}, "plugin", project_db, monkeypatch)
    assert deciding(project_db) == ALL
    assert lifecycle.unavailable_features({"plugins": registry}) == {gone}
    told = shown(project_db, registry, "admin")
    assert (told["notReady"], told["paused"]) == ([gone], [gone])


def test_with_a_plugins_folder_of_ones_own_the_page_says_that_the_server_decides(
    project_db, monkeypatch, tmp_path
):
    hand_over_row(project_db)
    registry = start(ALL, "plugin", project_db, monkeypatch, own_folder=tmp_path)
    assert deciding(project_db) == set()
    told = shown(project_db, registry, "admin")
    assert (set(told["notReady"]), told["paused"]) == (ALL, [])


def test_a_row_that_an_older_version_left_alone_counts_when_the_newer_one_is_back(
    project_db, monkeypatch
):
    """An older version does not know the setting nor the row: it decides itself and changes neither."""
    hand_over_row(project_db)
    kept = row(project_db)["value"]
    start(ALL, "plugin", project_db, monkeypatch)
    assert (deciding(project_db), row(project_db)["value"]) == (ALL, kept)


@pytest.mark.parametrize("feature", sorted(ALL))
def test_one_of_the_three_alone_is_refused_with_the_setting_to_use(feature):
    with pytest.raises(ValidationError, match="CHL_LIFECYCLE_DECIDER=plugin hands over all three"):
        Settings(**{f"{feature}_decider": "plugin"})


def test_an_admin_reads_who_really_decides_and_nobody_else_does(project_db, monkeypatch):
    registry = start(ALL, "core", project_db, monkeypatch)
    names = {*ALL, "automations", "scheduled-tasks", "watchdog-nudge", "release-report"}
    assert by(project_db, registry) == dict.fromkeys(names, "server")
    assert "decides" not in answer(project_db, registry, "member")

    hand_over_row(project_db)
    registry = start(ALL - {"deploy"}, "plugin", project_db, monkeypatch)
    slots = SimpleNamespace(decides=True, unavailable=False)
    monkeypatch.setattr(plugin_answers, "decides", lambda feature: feature == "watchdog-nudge")
    found = {id_: Builtin(id_, "ok") for id_ in ("watchdog-nudge", "release-report")}
    monkeypatch.setattr(plugins_router.builtin_plugins, "builtins", lambda *_: found)
    told = by(project_db, registry, scheduled_decider=slots, report_input=object())
    assert told == {
        "automations": "server",
        "scheduled-tasks": "plugin",
        "deploy": "paused",  # its package is gone
        "releases": "plugin",
        "milestones": "plugin",
        "watchdog-nudge": "plugin",
        "release-report": "compare",
    }


@pytest.mark.parametrize(
    ("package", "setting", "says"),
    [
        (Builtin("release-report", "removed"), "off", "removed"),
        # put back while the server runs: core reports again at once, the package comes later
        (Builtin("release-report", "removed", pending="restore"), "off", "server"),
        (Builtin("release-report", "removed", pending="restore"), "on", "paused"),
        (Builtin("release-report", "unavailable"), "compare", "not_compared"),
        (Builtin("release-report", "ok"), "compare", "compare"),
    ],
)
def test_it_says_who_decides_when_the_package_is_not_there(
    project_db, monkeypatch, package, setting, says
):
    monkeypatch.setattr(plugin_answers, "decides", lambda _: setting == "on")
    services = {"report_input": object()} if setting == "compare" else {}
    assert who_decides(services, project_db, {package.id: package})[package.id] == says


@pytest.mark.parametrize("there", [True, False])
def test_automations_are_only_called_compared_when_there_is_something_to_ask(
    project_db, monkeypatch, there
):
    rules = SimpleNamespace(decides=False, available=there)
    monkeypatch.setattr(automation_decider, "of", lambda _: rules)
    told = who_decides({}, project_db, {})["automations"]
    assert told == ("compare" if there else "not_compared")
