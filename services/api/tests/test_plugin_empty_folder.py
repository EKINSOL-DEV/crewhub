"""An EMPTY folder among the plugins is no plugin: the server starts without it and says so, and what was known under that name counts as gone.
One of ours that can hold a rule stops the start. In memory."""

import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.plugins import (
    decide_access,
    list_plugins,
    review_plugins,
    switch_plugin,
)
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginDecisionRequest, PluginSwitchRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import plugin_permissions
from crewhub_loops.plugins import fit
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import _switched_on, setup_plugins
from test_plugin_check import asks
from test_plugin_left_out import add, load, state_for
from test_plugin_left_out import db as db
from test_plugin_permissions import ADMIN, MEMBER, _install
from test_plugin_permissions import app as app


def lines_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("name", ["notes", *sorted(fit.STARTS_WITHOUT)])
def test_the_server_starts_without_an_empty_folder_and_names_it(
    tmp_path: Path, db: Database, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    (tmp_path / name).mkdir()
    registry = load(tmp_path, db)
    assert registry.empty_folders == (name,)
    assert registry.list() == [] and registry.left_out == ()  # gone, and not left out
    assert lines_of(caplog) == [
        f"plugins: the folder {tmp_path / name} is empty, so crewhub starts without it."
        " Put back what belongs in it and start crewhub again, or remove the folder"
    ]
    code, said = asks(tmp_path, db)  # the check before an update gives the same answer
    assert code == 0 and f"the plugin folder '{name}' is empty: crewhub starts without it" in said


def test_ours_that_can_hold_a_rule_stops_the_start_and_says_what_to_do(
    tmp_path: Path, db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    # a new plugin of ours stands here too, until somebody showed that no rule goes with it
    assert fit.OURS - fit.STARTS_WITHOUT.keys() == {"intake"}
    assert fit.STARTS_WITHOUT.keys() <= fit.OURS
    (tmp_path / "intake").mkdir()
    sentence = (
        f"plugin intake: its folder {tmp_path / 'intake'} is empty. It came with crewhub and can"
        " hold rules, so crewhub does not start without it."
        " Put back this folder from the same version of crewhub and start again"
    )
    with pytest.raises(PluginError) as refused:
        load(tmp_path, db)
    assert str(refused.value) == sentence
    assert lines_of(caplog) == ["plugin intake: empty_folder (PluginError)", sentence]
    code, said = asks(tmp_path, db)
    assert code == 4 and sentence in said


@pytest.mark.parametrize("inside", [".DS_Store", ".hidden/", "migrations/", "notes.txt"])
def test_a_folder_with_anything_in_it_stops_the_start_as_before(
    tmp_path: Path, db: Database, inside: str
) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / inside).mkdir() if inside.endswith("/") else (folder / inside).touch()
    with pytest.raises(PluginError, match=r"there is no plugin\.json"):
        load(tmp_path, db)


def test_a_link_to_an_empty_folder_stops_the_start_as_before(tmp_path: Path, db: Database) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "notes").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PluginError, match="not a symlink"):
        load(tmp_path / "plugins", db)


def start(directory: Path, db: Database) -> AppState:
    state = state_for(directory, db)
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    return state


def test_an_old_approval_holds_nothing_and_all_is_as_if_the_folder_were_gone(
    tmp_path: Path, app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `app` counts `demo` as ours, so that it can be on while the roles are on
    monkeypatch.setattr(fit, "STARTS_WITHOUT", {**fit.STARTS_WITHOUT, "demo": ""})
    _install(app)  # the roles are on, and `demo` is on in this project
    add(tmp_path, "demo", access={"permissions": [{"action": "ticket.create"}]})
    (tmp_path / "demo" / "plugin.py").write_text("def register(ctx):\n    pass\n")
    state = start(tmp_path, app.db)
    [row] = review_plugins(state, "alpha", ADMIN).reviews
    yes = PluginDecisionRequest(
        decision="approve", revision=row.revision, comparison=row.comparison
    )
    decide_access(state, "alpha", "demo", "stable", yes, ADMIN)
    assert _switched_on(state, "pr_1", "demo")  # approved and on: it works

    def seen() -> dict[str, Any]:
        state = start(tmp_path, app.db)
        with app.db.reading() as reader, pytest.raises(ApiError) as route:
            plugin_permissions.require_route_access(state, reader, "pr_1", "demo")
        with pytest.raises(ApiError) as on:
            switch_plugin(
                state, "alpha", "demo", PluginSwitchRequest(enabled=True, revision=1), ADMIN
            )
        listed = list_plugins(state, ADMIN).dump()
        listed.pop("emptyFolders", None)
        return {
            "works": _switched_on(state, "pr_1", "demo"),
            "route": (route.value.code, route.value.message),
            "switch on": (on.value.code, on.value.message),
            "reviews": review_plugins(state, "alpha", ADMIN).dump(),
            "listed": listed,
            "kept": [tuple(r) for r in app.db.query("SELECT * FROM plugin_permission_receipts")],
        }

    shutil.rmtree(tmp_path / "demo")
    gone = seen()
    (tmp_path / "demo").mkdir()
    assert seen() == gone
    assert gone["works"] is False and gone["switch on"][0] == "not_found"
    assert json.dumps(gone["reviews"]).count('"historical"') == 1


def test_only_an_admin_reads_the_name_of_the_folder(tmp_path: Path, app: AppState) -> None:
    (tmp_path / "notes").mkdir()
    state = start(tmp_path, app.db)
    assert list_plugins(state, ADMIN).dump()["emptyFolders"] == ["notes"]
    assert "emptyFolders" not in list_plugins(state, MEMBER).dump()
    (tmp_path / "notes").rmdir()
    assert "emptyFolders" not in list_plugins(start(tmp_path, app.db), ADMIN).dump()
