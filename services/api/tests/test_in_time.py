"""CL-862: a built-in plugin that decides has one second per write. Too late is a refusal with nothing saved, a way back
goes on, and after three times the plugin stays closed. In memory; a plugin that hangs waits for an event of the test,
and the second is put to nearly nothing or counted on a clock of the test."""

import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import automation_decider, automation_recovery, in_time, lifecycle
from crewhub_loops.domain import scheduled_tasks as tasks
from crewhub_loops.domain.beside import NoAnswerError
from crewhub_loops.domain.in_time import CLOSED_S, WITHIN_S, InTime
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins.loader import PluginRegistry
from crewhub_loops.plugins.who_decides import who_decides
from lifecycle_world import decide_with
from test_automation_candidate import dispatcher as dispatcher
from test_automation_candidate import stored_event
from test_automation_plugin import change, effects
from test_automation_plugin import plugin as plugin
from test_beside import milestone, release, save
from test_lifecycle_deploy import cancel, claim
from test_lifecycle_deploy import world as deploy_asked  # noqa: F401 - a fixture


@pytest.fixture
def clock():
    return SimpleNamespace(now=0.0)


@pytest.fixture
def go():
    """Lets every plugin that hangs go at the end."""
    event = threading.Event()
    yield event
    event.set()


def write():
    return SimpleNamespace(plugins_waited=in_time.Waited())


def returned(plugin):
    """The thread that hung is back, and the place is free."""
    for thread in threading.enumerate():
        if thread.name == f"asks-{plugin.name}":
            thread.join(5)
    assert plugin._box is None


def test_an_answer_in_time_is_used_and_the_place_is_free_for_the_next_at_once():
    plugin, tx, threads = InTime("deploy", limit=60), write(), set()
    for n in range(20):
        assert plugin.ask(tx, lambda n=n: threads.add(threading.get_ident()) or n) == n
    assert threading.get_ident() not in threads and not plugin.closed


def test_a_plugin_that_hangs_is_given_up_and_its_late_answer_is_never_used(go, clock):
    plugin, began, asked = (
        InTime("deploy", limit=0.01, clock=lambda: clock.now),
        threading.Event(),
        [],
    )

    def hangs():
        began.set()
        go.wait(5)
        return "late"

    with pytest.raises(NoAnswerError, match="too_late"):
        plugin.ask(write(), hangs)
    assert began.wait(5)
    for at in (0, 1, CLOSED_S):  # it still hangs: nobody waits, and no second thread
        clock.now = at
        with pytest.raises(NoAnswerError, match="closed"):
            plugin.ask(write(), lambda: asked.append(1))
    go.set()
    returned(plugin)
    assert plugin.closed and not plugin.shut  # back, and it rests for a minute
    clock.now += CLOSED_S
    assert plugin.ask(write(), lambda: "new") == "new" and not asked


def ask_beside(plugin, question, out):
    """A second question from another thread, as a second person."""

    def run():
        try:
            out.append(plugin.ask(write(), question))
        except NoAnswerError as exc:
            out.append(exc.reason)

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_two_questions_at_once_are_both_answered_one_after_the_other(go):
    plugin, began, out = InTime("deploy", limit=5), threading.Event(), []
    running = []

    def first():
        running.append("first")
        began.set()
        go.wait(5)
        running.append("first is done")
        return "one"

    one = ask_beside(plugin, first, out)
    assert began.wait(5)
    more = [ask_beside(plugin, lambda n=n: running.append(n) or n, out) for n in range(5)]
    assert not plugin.closed and running == ["first"]  # they wait, and nobody is refused
    go.set()
    for thread in (one, *more):
        thread.join(5)
    assert sorted(map(str, out)) == ["0", "1", "2", "3", "4", "one"]
    assert running[:2] == ["first", "first is done"] and not plugin.closed


def test_who_waits_for_a_question_that_becomes_late_is_refused_with_it(go):
    plugin, began, out, asked = InTime("deploy", limit=0.03), threading.Event(), [], []
    one = ask_beside(plugin, lambda: began.set() or go.wait(5), out)
    assert began.wait(5)
    two = ask_beside(plugin, lambda: asked.append(1), out)
    for thread in (one, two):
        thread.join(5)
    assert not asked and out[0] in ("too_late", "closed") and len(out) == 2


def test_waiting_for_another_question_blames_nobody(go, clock):
    plugin, began, out = InTime("deploy", limit=5), threading.Event(), []
    one = ask_beside(plugin, lambda: began.set() or go.wait(5) and "one", out)
    assert began.wait(5)
    tx = write()
    tx.plugins_waited.seconds = 4.99  # this write has nearly used its own second
    with pytest.raises(NoAnswerError, match="too_late"):
        plugin.ask(tx, lambda: "two")
    assert not plugin.closed
    go.set()
    one.join(5)
    assert out == ["one"]


def test_one_that_never_comes_back_stays_closed_after_three_minutes(go, clock):
    plugin, began = InTime("deploy", limit=0.01, clock=lambda: clock.now), threading.Event()
    with pytest.raises(NoAnswerError):
        plugin.ask(write(), lambda: began.set() or go.wait(5))
    assert began.wait(5)
    seen = []
    for _ in range(3):
        clock.now += CLOSED_S
        assert plugin.closed
        seen.append(plugin.shut)
    assert seen == [False, False, True]


def test_the_second_is_for_all_questions_of_one_write_and_the_slowest_plugin_is_closed(clock):
    slow, quick = (InTime(name, clock=lambda: clock.now) for name in ("deploy", "automations"))

    def takes(seconds):
        clock.now += seconds

    tx = write()
    for _ in range(2):
        slow.ask(tx, lambda: takes(0.45))
    with pytest.raises(NoAnswerError, match="too_late"):
        quick.ask(tx, lambda: takes(0.2))
    assert slow.closed and not quick.closed
    quick.ask(write(), lambda: takes(0.2))  # another write has its own second


def test_a_busy_server_is_not_the_fault_of_a_plugin(clock, monkeypatch):
    plugin = InTime("deploy", clock=lambda: clock.now)
    run = plugin._run

    def slow_hop(box):
        clock.now += 2
        run(box)

    monkeypatch.setattr(plugin, "_run", slow_hop)
    with pytest.raises(NoAnswerError, match="too_late"):  # the write does not wait longer
        plugin.ask(write(), lambda: "well")
    returned(plugin)
    assert not plugin.closed


def test_a_question_that_got_no_turn_is_never_asked_and_frees_the_place(go, monkeypatch):
    plugin, asked = InTime("deploy", limit=0.01), []
    run = plugin._run
    monkeypatch.setattr(plugin, "_run", lambda box: go.wait(5) and run(box))
    with pytest.raises(NoAnswerError, match="too_late"):
        plugin.ask(write(), lambda: asked.append(1))
    monkeypatch.setattr(plugin, "_run", run)
    plugin._limit = 5
    assert plugin.ask(write(), lambda: "well") == "well"  # the next write is not refused
    go.set()
    returned(plugin)
    assert not asked and not plugin.closed


@pytest.mark.parametrize(("gap", "shut"), [(WITHIN_S / 2, False), (CLOSED_S, True)])
def test_three_times_within_an_hour_closes_it_until_the_next_start(clock, gap, shut):
    plugin = InTime("deploy", clock=lambda: clock.now)

    def slow():
        clock.now += 2

    for n in range(3):
        clock.now += gap
        with pytest.raises(NoAnswerError, match="too_late"):
            plugin.ask(write(), slow)
        assert plugin.shut == (shut and n == 2)
    clock.now += 10 * WITHIN_S
    assert plugin.closed == shut


@pytest.mark.parametrize("fault", [ValueError, SystemExit])
def test_a_plugin_that_fails_gives_its_place_back_and_ends_nothing(fault):
    plugin = InTime("deploy")

    def fails():
        raise fault

    for _ in range(2):
        with pytest.raises((ValueError, NoAnswerError)):
            plugin.ask(write(), fails)
    assert plugin.ask(write(), lambda: "well") == "well"


def hanging(judge, go, monkeypatch, name="_ask"):
    judge.in_time = InTime("deploy", limit=0.01)
    seen = []

    def ask(*question):
        seen.append(question)
        return lambda: go.wait(5)

    monkeypatch.setattr(judge, name, ask)
    return seen


@pytest.mark.parametrize("step", [release, milestone])
def test_new_work_is_refused_with_nothing_saved_when_the_plugin_hangs(
    project_db, request, monkeypatch, go, step
):
    judge, act = step(project_db, lambda name: decide_with(project_db, name), request)
    hanging(judge, go, monkeypatch)
    before = [tuple(r) for r in project_db.query("SELECT * FROM events")]
    for _ in range(2):  # the second one is refused at once
        with pytest.raises(ApiError) as refused:
            act()
        assert refused.value.status == 503
        assert refused.value.message.endswith(
            "gave no usable answer, so nothing was changed. Try again later."
        )
    assert [tuple(r) for r in project_db.query("SELECT * FROM events")] == before
    with write_tx(project_db) as tx:  # the lock is free
        tx.execute("UPDATE projects SET name = name")


def test_a_way_back_works_while_the_plugin_hangs_and_when_it_stays_closed(
    deploy_asked,  # noqa: F811
    monkeypatch,
    go,
):
    judge = decide_with(deploy_asked, "deploy")
    seen = hanging(judge, go, monkeypatch)
    assert claim(deploy_asked)["state"] == "running"
    judge.in_time.shut = True
    assert cancel(deploy_asked, 2)["state"] == "cancelling"
    assert not any(isinstance(cell, Tx) for question in seen for cell in question[2].values())


def write_tx_decides(db):
    """Closed between the first look and the question itself."""
    with write_tx(db) as tx:
        lifecycle.decide(db, tx, "deploy", "alpha", {}, lifecycle.Choices("running"), new_work=True)


def test_a_plugin_that_stays_closed_is_shown_and_its_reason_is_true(project_db):
    judge = decide_with(project_db, "deploy")
    registry = PluginRegistry(deciding_lifecycles=frozenset({"deploy"}))
    registry.judges = {"deploy": judge}
    services = {"plugins": registry}
    lifecycle.require_new(services, "deploy")
    judge.in_time.shut = True
    assert lifecycle.unavailable_features(services) == {"deploy"}
    assert who_decides(services, project_db, {})["deploy"] == "paused"
    for refuse in (
        lambda: lifecycle.require_new(services, "deploy"),
        lambda: lifecycle.require_started(project_db, "deploy"),
        lambda: write_tx_decides(project_db),
    ):
        with pytest.raises(ApiError) as refused:
            refuse()
        assert refused.value.message == (
            "Deploy answered too late three times within an hour, so new work is paused."
            " History stays readable and clearing up still works."
            " An admin can try again under Settings, Features."
        )


def test_a_slot_stays_due_while_the_plugin_is_too_late_and_runs_when_it_is_back(
    project_db, monkeypatch, go
):
    monkeypatch.setattr(tasks, "_tick_no", [0])
    monkeypatch.setattr(tasks, "_failing", {})
    due = tasks.parse_iso(save(project_db, None)["nextRunAt"]) + timedelta(minutes=1)
    judge = tasks.Decider(lambda *_: lambda: go.wait(5) and None, decides=True)
    judge.in_time = InTime("scheduled tasks", limit=0.01)
    assert tasks.tick(project_db, None, now=due, decider=judge) == 0
    assert judge.resting and not judge.unavailable
    assert tasks.tick(project_db, None, now=due, decider=judge) == 0  # not even asked
    go.set()
    returned(judge.in_time)
    judge.in_time = InTime("scheduled tasks")
    for _ in range(4):  # the one that was asked waits a few ticks, as after any failure
        tasks.tick(project_db, None, now=due, decider=judge)
    assert [r["state"] for r in project_db.query("SELECT state FROM scheduled_task_runs")] == [
        "pending"
    ]


def test_an_event_waits_for_an_automation_plugin_that_is_too_late(
    project_db, plugin, monkeypatch, go
):
    stored_event(project_db)
    plugin.mode("on")
    host = automation_decider.of(project_db)
    put = host._put
    host.in_time = InTime("automations", limit=0.01)
    monkeypatch.setattr(host, "_put", lambda *asked: go.wait(5) and put(*asked))
    seq = change(project_db)
    assert project_db.query_one("SELECT 1 FROM events WHERE seq = ?", (seq,))  # the change is kept
    assert effects(project_db)[:2] == ([], 0)
    automation_recovery.tick(project_db, None)
    assert automation_recovery.read(project_db, "alpha")["waiting"] == 1
    go.set()
    returned(host.in_time)
    host.in_time = InTime("automations", limit=in_time.LIMIT_S)
    automation_recovery.tick(project_db, None)
    assert effects(project_db)[1] == 1 and len(effects(project_db)[0]) == 1
