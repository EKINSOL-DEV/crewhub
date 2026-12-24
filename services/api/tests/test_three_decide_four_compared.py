"""CL-863: three built-in plugins decide while the other four are still compared. The real start with the packages that
ship, in memory; a plugin that hangs waits for an event of the test."""

import threading
from datetime import timedelta
from functools import partial

from crewhub_loops.domain import features, lifecycle, plugin_answers
from crewhub_loops.domain import scheduled_tasks as tasks
from crewhub_loops.domain.builtin_plugins import builtins
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.domain.report_input import ReportSample
from crewhub_loops.domain.shadow_tap import ShadowDelivery
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.dispatch import Session
from crewhub_loops.plugins.who_decides import who_decides
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import parse_iso, utcnow
from crewhub_loops.watchdog import scheduled_setup, shadow_setup
from lifecycle_world import compared, started
from test_automation_candidate import stored_event
from test_beside import deploy, milestone, release, save
from test_lifecycle_deploy import world as deploy_asked  # noqa: F401 - a fixture

DECIDE = {"automations", "scheduled-tasks", "watchdog-nudge"}
LIFECYCLES = ("deploy", "releases", "milestones")
COMPARED = {*LIFECYCLES, "release-report"}
MIX = {
    "automations_plugin": "on",
    "scheduled_decider": "plugin",
    "builtin_nudges_decide": "on",
    "builtin_report_shadow": "on",
    **{f"{feature}_decider": "compare" for feature in LIFECYCLES},
}


def test_the_three_that_decide_go_on_while_the_four_that_are_compared_hang(
    project_db, request, monkeypatch
):
    db, go, asked = project_db, threading.Event(), []
    monkeypatch.delenv("CHL_SCHEDULED_TASKS_FORCE_OFF", raising=False)
    monkeypatch.setattr(tasks, "_tick_no", [0])
    monkeypatch.setattr(shadow_setup, "InTime", partial(InTime, limit=0.01), raising=False)
    run = Session._run

    def hangs(session, spec, impl, kwargs):
        asked.append(impl.feature_id)
        if impl.feature_id in COMPARED:
            go.wait(5)
        return run(session, spec, impl, kwargs)

    state = started(DECIDE | COMPARED, db, monkeypatch, **MIX)
    settings = Settings.model_construct(**MIX)
    slots = state.services["scheduled_decider"] = scheduled_setup.make_decider(state, settings)
    made = shadow_setup.wire_builtins(state, settings)
    state.services["report_input"] = made.report_input
    told = who_decides(state.services, db, builtins(db, state.services["plugins"]))
    assert told == dict.fromkeys(DECIDE, "plugin") | dict.fromkeys(COMPARED, "compare")

    judges = [lifecycle.of(db, feature) for feature in LIFECYCLES]
    writes = [
        write(db, lambda name: lifecycle.of(db, name), request)[1]
        for write in (deploy, release, milestone)
    ]
    for key in ("release_report", "watchdog_nudge"):
        features.set_feature(db, None, "alpha", key, True, revision=0, actor_id="ada")
    stored_event(db)
    due = parse_iso(save(db, slots)["nextRunAt"]) + timedelta(minutes=1)
    monkeypatch.setattr(Session, "_run", hangs)
    try:
        assert all(write() for write in writes)  # crewhub decides, its answer waits for nobody
        words = ("", "", "", "")
        sample = ReportSample("pr_1", "v1", "2026-01-01", 1, (("AL-1", "T"),), False, words)
        made.report_input._items.put_nowait(sample)
        made.tick()  # the round of the watchdog: it goes on without the answer
        fell_away = db.query("SELECT outcome, count FROM builtin_shadow")
        assert [tuple(row) for row in fell_away] == [("skipped", 1)]
        new = create_ticket(db, None, actor_id="ada", project="alpha", title="New")["id"]
        assert db.query("SELECT 1 FROM ticket_labels WHERE ticket_id = ?", (new,))  # the rule ran
        assert tasks.tick(db, None, now=due, decider=slots) == 1
        with write_tx(db) as tx:
            nudge = ShadowDelivery("stalled", "AL-1", "pr_1", utcnow(), "nudge", True)
            assert plugin_answers.ask(plugin_answers.NUDGES, lambda: nudge, tx) is True
    finally:
        go.set()
        made.close(stopped=True, deadline=float("inf"))
    assert [compared(judge) for judge in judges] == [(1, 0, 0)] * 3
    assert set(asked) == DECIDE | COMPARED
