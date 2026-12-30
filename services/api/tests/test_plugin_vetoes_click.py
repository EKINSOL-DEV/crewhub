"""CL-854: what a check of a plugin does is not done by the click that runs at that moment."""

import threading
from typing import Any

import pytest

from crewhub_loops.api.state import AppState
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins import click
from crewhub_loops.plugins.hook_context import Sdk2Context
from sdk2_context import clicked, opened_sdk2_context
from test_plugin_permissions import ADMIN
from test_plugin_permissions import app as app
from test_plugin_vetoes import FAULT, opened, put_in, refused, saved  # noqa: F401

TASK, VALUES = "twg.bitbucket.prs", {"workspace": "ws", "repo": "repo"}


def second(app: AppState) -> Sdk2Context:
    told = {
        "id": "second",
        "title": "Second",
        "sdk": 2,
        "version": "1.0.0",
        "requires": {"hooks": ">=2.1.0 <3.0.0"},
        "commands": ["comment.create", "host_task.ask"],
        "hostTasks": [TASK],
    }
    return opened_sdk2_context(PluginManifest.model_validate(told), app.db, app.bus)


@pytest.mark.parametrize("handed_on", [False, True])
@pytest.mark.parametrize("what", ["comment", "host_task"])
def test_a_check_writes_nothing_with_the_click_that_runs(
    app: AppState,  # noqa: F811
    what: str,
    handed_on: bool,
) -> None:
    """`handed_on`: also when the check would know the click, which it does not."""
    HostKeys(app.db).enroll("mac-a", host_key_digest("k" * 43), local=True)
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at) VALUES ('tk_000000000001', 'AL-1',"
            " 'pr_1', 1, 'T', 'task', 'planned', 'ada', 't', 't', 't')"
        )
    ctx, said, done = second(app), [], threading.Event()

    def write() -> None:
        if what == "comment":
            ctx.comment("AL-1", actor_id=ADMIN.id, text="x")
        else:
            ctx.host_task(TASK, VALUES, asked_by=ADMIN)

    def check(_: Any) -> bool:
        assert click._current.get() is None  # the thread of a check starts without it
        try:
            if handed_on:
                click._current.set(now)
            write()
        except Exception as error:
            said.append(getattr(error, "message", "") or str(error))
            raise
        finally:
            done.set()
        return True

    put_in(app, check)
    with clicked("second", ADMIN.id, "pr_1") as now:
        assert refused(app) == FAULT
        assert done.wait(5)
    assert len(said) == 1 and "a check may not use the database" in said[0]
    for table in ("comments", "host_tasks"):
        assert app.db.query_one(f"SELECT count(*) AS n FROM {table}")["n"] == 0  # noqa: S608
    with clicked("second", ADMIN.id, "pr_1"):
        write()  # the same click, outside a check
    assert saved(app) == 0
